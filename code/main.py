#!/usr/bin/env python3
"""
Entry point: run the Gemini planning agent over a requests CSV and write
``output.csv``.

The agent (``agent.py``) is the only source of decisions. This module handles
input selection, bounded concurrency, resumable output and the CSV contract.
A failed case is retried with exponential backoff and then, after the first
pass, one automatic ``--resume``-style pass picks up every remaining case.

Usage:
    python code/main.py --input dataset/marketing_requests.csv \
        --output output.csv --resume
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
DATASET_DIR = REPO_ROOT / "dataset"

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import OUTPUT_KEYS, delete_trace, run_agent  # noqa: E402
from llm_client import CONCURRENCY  # noqa: E402

DEFAULT_INPUT = DATASET_DIR / "marketing_requests.csv"
DEFAULT_OUTPUT = REPO_ROOT / "output.csv"


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------

def load_requests(path: Path, limit: Optional[int] = None) -> List[Dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if limit is not None:
        rows = rows[:limit]
    return rows


def load_existing_rows(path: Path) -> Dict[str, Dict[str, str]]:
    if not path.is_file():
        return {}
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return {row["case_id"]: row for row in reader if row.get("case_id")}


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _clean_text_tree(value: Any) -> Any:
    """Remove invalid replacement characters from model text before writing."""
    if isinstance(value, str):
        return value.replace("\ufffd", "-")
    if isinstance(value, list):
        return [_clean_text_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean_text_tree(item) for key, item in value.items()}
    return value


def build_output_row(case_id: str, plan: Dict[str, Any]) -> Dict[str, str]:
    """Map the agent's plan onto the output contract without inventing data."""
    missing = [key for key in (
        "allocations", "unallocated_budget_usd", "decision_metrics",
        "creative_recommendations", "comparisons", "evidence_refs", "rationale",
    ) if key not in plan]
    if missing:
        raise ValueError(f"{case_id}: plan is missing {missing}")

    for key in ("allocations", "decision_metrics", "creative_recommendations",
                "comparisons", "evidence_refs"):
        if not isinstance(plan[key], list):
            raise ValueError(f"{case_id}: plan field '{key}' is not an array")
    if not isinstance(plan["rationale"], str) or not plan["rationale"].strip():
        raise ValueError(f"{case_id}: plan rationale is empty")

    unallocated = round(float(plan["unallocated_budget_usd"]), 2)
    unallocated_text = f"{unallocated:.2f}".rstrip("0").rstrip(".")

    allocations = _clean_text_tree(plan["allocations"])
    decision_metrics = _clean_text_tree(plan["decision_metrics"])
    creative = _clean_text_tree(plan["creative_recommendations"])
    comparisons = _clean_text_tree(plan["comparisons"])
    evidence = _clean_text_tree(plan["evidence_refs"])
    rationale = _clean_text_tree(plan["rationale"])

    return {
        "case_id": case_id,
        "allocations_json": _compact(allocations),
        "unallocated_budget_usd": unallocated_text,
        "decision_metrics_json": _compact(decision_metrics),
        "creative_recommendations_json": _compact(creative),
        "comparisons_json": _compact(comparisons),
        "evidence_refs_json": _compact(evidence),
        "rationale": rationale.replace("\r", " ").replace("\n", " ").strip(),
    }


def write_output(path: Path, rows: List[Dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=OUTPUT_KEYS, lineterminator="\n", quoting=csv.QUOTE_MINIMAL
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row[key] for key in OUTPUT_KEYS})
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

async def process_case(
    request: Dict[str, str],
    semaphore: asyncio.Semaphore,
    *,
    resume: bool,
    attempts: int = 3,
) -> Dict[str, str]:
    case_id = request["case_id"]
    async with semaphore:
        started = time.monotonic()
        last_error: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                plan = await run_agent(case_id, resume=resume)
                row = build_output_row(case_id, plan)
                elapsed = time.monotonic() - started
                print(f"[DONE] {case_id} in {elapsed:.1f}s (attempt {attempt})")
                return row
            except Exception as exc:  # noqa: BLE001 - retried below
                last_error = exc
                print(f"[WARN] {case_id} attempt {attempt} failed: {type(exc).__name__}: {exc}")
                # A completed trace with an invalid plan must not be resumed;
                # remove it so the retry regenerates the whole case.
                delete_trace(case_id)
                if attempt < attempts:
                    backoff = min(60.0, 4.0 * (2 ** (attempt - 1)))
                    await asyncio.sleep(backoff)
        raise RuntimeError(f"{case_id} failed after {attempts} attempts: {last_error}")


async def run(
    input_csv: Path,
    output_csv: Path,
    *,
    limit: Optional[int],
    resume: bool,
) -> Dict[str, Any]:
    run_started = time.monotonic()
    requests = load_requests(input_csv, limit)
    if not requests:
        raise SystemExit(f"No requests found in {input_csv}")

    existing = load_existing_rows(output_csv) if resume else {}
    pending = [r for r in requests if r["case_id"] not in existing]
    order = {r["case_id"]: idx for idx, r in enumerate(requests)}
    total = len(requests)
    completed = len(existing)
    completed_lock = asyncio.Lock()
    progress_started = time.monotonic()

    print(
        f"[INFO] {total} cases requested from {input_csv.name}; "
        f"{len(existing)} already in {output_csv.name}; {len(pending)} to run; "
        f"concurrency={CONCURRENCY}"
    )

    rows_by_case: Dict[str, Dict[str, str]] = dict(existing)

    def write_progress() -> None:
        ordered = [rows_by_case[r["case_id"]] for r in requests if r["case_id"] in rows_by_case]
        write_output(output_csv, ordered)

    pass_number = 1
    while pending and pass_number <= 2:
        semaphore = asyncio.Semaphore(max(1, CONCURRENCY))

        async def wrapped(request: Dict[str, str]) -> Dict[str, str]:
            nonlocal completed
            row = await process_case(request, semaphore, resume=resume)
            async with completed_lock:
                rows_by_case[request["case_id"]] = row
                completed += 1
                if completed % 25 == 0 or completed == total:
                    elapsed = time.monotonic() - progress_started
                    rate = completed / elapsed if elapsed > 0 else 0.0
                    remaining = max(0, total - completed)
                    eta = remaining / rate if rate > 0 else 0.0
                    print(
                        f"[PROGRESS] {completed}/{total} cases "
                        f"({elapsed:.0f}s, {rate:.2f} cases/s, ETA {eta:.0f}s)"
                    )
                    write_progress()
            return row

        print(f"[INFO] pass {pass_number}: running {len(pending)} case(s)")
        results = await asyncio.gather(
            *[wrapped(req) for req in pending],
            return_exceptions=True,
        )

        failed: List[Dict[str, str]] = []
        for req, result in zip(pending, results):
            if isinstance(result, Exception):
                print(f"[ERROR] {req['case_id']}: {result}")
                failed.append(req)
            else:
                rows_by_case[req["case_id"]] = result

        write_progress()
        print(
            f"[INFO] pass {pass_number} complete: "
            f"{len(pending) - len(failed)} ok, {len(failed)} failed"
        )
        if not failed:
            break
        pending = failed
        pass_number += 1
        if pending and pass_number <= 2:
            print(f"[INFO] retrying {len(pending)} failed case(s) in one resume pass")
            # Keep completed traces and output rows; the retry pass behaves
            # exactly like --resume for the remaining cases.
            resume = True

    rows = [rows_by_case[r["case_id"]] for r in requests if r["case_id"] in rows_by_case]
    rows.sort(key=lambda r: order.get(r["case_id"], 10**9))
    write_output(output_csv, rows)

    elapsed = round(time.monotonic() - run_started, 2)
    print(f"[INFO] Wrote {len(rows)} rows to {output_csv} in {elapsed:.2f}s")
    if len(rows) != total:
        missing = [r["case_id"] for r in requests if r["case_id"] not in rows_by_case]
        for case_id in missing:
            print(f"[ERROR] missing case: {case_id}")
        raise SystemExit(1)

    return {"cases": len(rows), "elapsed_seconds": elapsed, "output": str(output_csv)}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the marketing planning agent")
    parser.add_argument("--input", type=str, default=str(DEFAULT_INPUT))
    parser.add_argument("--output", type=str, default=str(DEFAULT_OUTPUT))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--resume", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_csv = Path(args.input)
    if not input_csv.is_absolute():
        input_csv = (REPO_ROOT / input_csv).resolve() if (REPO_ROOT / input_csv).is_file() else Path(args.input)
    output_csv = Path(args.output)
    if not output_csv.is_absolute():
        output_csv = (REPO_ROOT / output_csv).resolve()

    asyncio.run(
        run(input_csv, output_csv, limit=args.limit, resume=args.resume)
    )


if __name__ == "__main__":
    main()
