#!/usr/bin/env python3
"""
Evaluator for the marketing planning agent.

Reads the generated output CSV, the scored requests CSV and the per-case agent
traces, then writes:

  * ``evaluation.md``    - one verdict per scored case (Evidence, Reasoning,
                           Decision) plus deterministic contract checks
  * ``usage_report.md``  - model mix, call counts, token totals, per-request
                           averages and USD cost for the final full run

The deterministic checks are reproducible offline. The LLM judge batches twenty
cases per ``EVAL_MODEL`` call (25 calls for 500 cases) and reviews the same
Evidence / Reasoning / Decision dimensions against the returned dossier facts.

Run from the repository root:
    python code/evaluation/main.py \
        --input dataset/marketing_requests.csv --output output.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

EVAL_DIR = Path(__file__).resolve().parent
CODE_DIR = EVAL_DIR.parent
REPO_ROOT = CODE_DIR.parent

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from verifier import (  # noqa: E402
    OUTPUT_COLUMNS,
    load_output,
    verify_case,
)
from tools import build_dossier, inspect_creatives  # noqa: E402

LLM_CLIENT_AVAILABLE = True
try:  # pragma: no cover - optional dependency at import time
    from llm_client import EVAL_MODEL, call_eval, parse_json_response
except Exception:  # noqa: BLE001
    LLM_CLIENT_AVAILABLE = False

TRACES_DIR = CODE_DIR / "traces"
USAGE_LOG_PATH = CODE_DIR / "cache" / "usage_log.jsonl"
CREATIVE_INDEX_PATH = CODE_DIR / "cache" / "creative_index.json"

# Official Gemini API pricing, December 2026 (USD per 1M tokens).
MODEL_RATES: Dict[str, Dict[str, float]] = {
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    "gemini-3.6-flash": {"input": 0.75, "output": 3.75},
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75},
    "gemini-3-flash-preview": {"input": 0.50, "output": 3.00},
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50},
}

JUDGE_BATCH_SIZE = 20


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_requests_from(path: Path) -> Dict[str, Dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        return {row["case_id"]: row for row in csv.DictReader(f)}


def load_traces(traces_dir: Path = TRACES_DIR) -> Dict[str, Dict[str, Any]]:
    traces: Dict[str, Dict[str, Any]] = {}
    if not traces_dir.is_dir():
        return traces
    for path in sorted(traces_dir.glob("*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                trace = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if trace.get("case_id"):
            traces[trace["case_id"]] = trace
    return traces


def load_usage(path: Path = USAGE_LOG_PATH) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if not path.is_file():
        return records
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records


# ---------------------------------------------------------------------------
# File-level audit
# ---------------------------------------------------------------------------

def audit_output_file(path: Path, expected_case_ids: List[str]) -> Dict[str, Any]:
    issues: List[str] = []
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return {"issues": [f"not valid UTF-8: {exc}"], "rows": 0, "unique_cases": 0}

    if "\ufffd" in text:
        issues.append(f"{text.count(chr(0xFFFD))} U+FFFD replacement character(s)")
    if "\r" in text:
        issues.append(f"{text.count(chr(13))} CR byte(s); expected pure LF")

    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        header = list(reader.fieldnames or [])
        rows = list(reader)
    if header != OUTPUT_COLUMNS:
        issues.append(f"header mismatch: {header}")
    if len(rows) != len(expected_case_ids):
        issues.append(f"{len(rows)} data rows; expected {len(expected_case_ids)}")
    case_ids = [row.get("case_id") for row in rows]
    if len(set(case_ids)) != len(case_ids):
        issues.append("duplicate case_id rows")
    missing = sorted(set(expected_case_ids) - set(case_ids))
    extra = sorted(set(case_ids) - set(expected_case_ids))
    if missing:
        issues.append(f"missing case ids: {missing[:10]}")
    if extra:
        issues.append(f"unexpected case ids: {extra[:10]}")

    for row in rows:
        for field in OUTPUT_COLUMNS:
            value = row.get(field)
            if value is None:
                issues.append(f"{row.get('case_id')}: missing column {field}")
                continue
            if not field.endswith("_json"):
                continue
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                issues.append(f"{row.get('case_id')}: {field} invalid JSON: {exc}")
                continue
            compact = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
            if value != compact:
                issues.append(f"{row.get('case_id')}: {field} is not compact single-line JSON")
    return {
        "issues": issues,
        "rows": len(rows),
        "unique_cases": len(set(case_ids)),
        "bytes": len(raw),
    }


# ---------------------------------------------------------------------------
# Per-case deterministic evaluation
# ---------------------------------------------------------------------------

def _metric_pairs(metrics: List[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for metric in metrics:
        scope = metric.get("scope") or {}
        pair = (
            str(metric.get("ad_variant_id") or ""),
            str(scope.get("scope_id") or "") if isinstance(scope, dict) else "",
        )
        if all(pair):
            pairs[pair] = metric
    return pairs


def _close(a: Any, b: Any, tolerance: float = 0.011) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tolerance
    except (TypeError, ValueError):
        return False


def evaluate_case(
    case_id: str,
    output_row: Dict[str, str],
    request: Dict[str, str],
    trace: Optional[Dict[str, Any]],
    dossier: Dict[str, Any],
    file_issues: List[str],
) -> Dict[str, Any]:
    evidence_issues: List[str] = []
    reasoning_issues: List[str] = []
    decision_issues: List[str] = list(file_issues)

    # -- evidence retrieval --------------------------------------------------
    if trace is None:
        evidence_issues.append("no agent trace found")
        tool_names: List[str] = []
    else:
        tool_names = list(trace.get("tool_names") or [])
        if trace.get("tool_calls"):
            tool_names = [call.get("name", "") for call in trace["tool_calls"]]
        for required in ("get_case_dossier", "inspect_creatives", "verify_plan"):
            if required not in tool_names:
                evidence_issues.append(f"agent did not call {required}")
        if trace.get("status") != "completed":
            evidence_issues.append(f"trace status is {trace.get('status')!r}")
        if not trace.get("verification"):
            evidence_issues.append("no verify_plan verdict recorded")
        elif not trace["verification"].get("pass"):
            decision_issues.append("final plan failed verify_plan")
        if int(trace.get("token_usage", {}).get("calls") or 0) > 4:
            reasoning_issues.append(
                f"used {trace.get('token_usage', {}).get('calls')} model calls"
            )

    refs = json.loads(output_row.get("evidence_refs_json") or "[]")
    if not refs:
        evidence_issues.append("evidence_refs_json is empty")
    for idx, ref in enumerate(refs):
        if not ref.get("source_id") or not ref.get("detail"):
            evidence_issues.append(f"evidence_refs[{idx}] missing source_id/detail")

    # -- reasoning: exact dossier metric fidelity ---------------------------
    metrics = json.loads(output_row.get("decision_metrics_json") or "[]")
    allocated = json.loads(output_row.get("allocations_json") or "[]")
    funded = {
        (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        for a in allocated
    }
    reported = _metric_pairs(metrics)
    reference = _metric_pairs(dossier.get("reference_decision_metrics", []))

    for pair in sorted(funded - set(reported)):
        reasoning_issues.append(f"funded pair {pair[0]}/{pair[1]} missing decision metrics")
    for pair in sorted(set(reference) - set(reported)):
        reasoning_issues.append(f"eligible pair {pair[0]}/{pair[1]} not reported")
    for pair in sorted(set(reported) & set(reference)):
        got, expected = reported[pair], reference[pair]
        for arm in ("primary", "secondary"):
            got_arm = got.get(arm) or {}
            exp_arm = expected.get(arm) or {}
            if got_arm.get("status") != exp_arm.get("status"):
                reasoning_issues.append(
                    f"{pair[0]}/{pair[1]} {arm} status {got_arm.get('status')!r} "
                    f"!= dossier {exp_arm.get('status')!r}"
                )
            if not _close(got_arm.get("value"), exp_arm.get("value")):
                reasoning_issues.append(
                    f"{pair[0]}/{pair[1]} {arm} value {got_arm.get('value')!r} "
                    f"!= dossier {exp_arm.get('value')!r}"
                )
            if arm == "secondary":
                if got_arm.get("operator", "<=") != exp_arm.get("operator", "<="):
                    reasoning_issues.append(f"{pair[0]}/{pair[1]} secondary operator mismatch")
                if not _close(got_arm.get("limit"), exp_arm.get("limit")):
                    reasoning_issues.append(f"{pair[0]}/{pair[1]} secondary limit mismatch")
                if bool(got_arm.get("meets_limit")) != bool(exp_arm.get("meets_limit")):
                    reasoning_issues.append(f"{pair[0]}/{pair[1]} secondary meets_limit mismatch")

    for idx, metric in enumerate(metrics):
        secondary = metric.get("secondary") or {}
        value, limit = secondary.get("value"), secondary.get("limit")
        operator, meets = secondary.get("operator", "<="), secondary.get("meets_limit")
        if value is not None and limit is not None and meets is not None:
            expected = value >= limit if operator == ">=" else value <= limit
            if bool(meets) != bool(expected):
                reasoning_issues.append(
                    f"meets_limit={meets} contradicts {value} {operator} {limit}"
                )

    creatives = json.loads(output_row.get("creative_recommendations_json") or "[]")
    for idx, creative in enumerate(creatives):
        reference_text = str(creative.get("reference") or "")
        element = str(creative.get("element") or "").lower()
        if "video" in element:
            if not any(ch.isdigit() for ch in reference_text):
                reasoning_issues.append(
                    f"creative_recommendations[{idx}] mentions video without a timestamp"
                )
            elif not (
                "–" in reference_text
                or "-" in reference_text
                or re_time_window(reference_text)
            ):
                reasoning_issues.append(
                    f"creative_recommendations[{idx}] video reference is not MM:SS–MM:SS"
                )

    comparisons = json.loads(output_row.get("comparisons_json") or "[]")
    for idx, comparison in enumerate(comparisons):
        status = comparison.get("status")
        if status == "analyzed" and not comparison.get("finding"):
            reasoning_issues.append(f"comparisons[{idx}] analyzed without a finding")
        if status == "proposed" and not comparison.get("decision_rule"):
            reasoning_issues.append(f"comparisons[{idx}] proposed without a decision_rule")

    # -- decision ------------------------------------------------------------
    decision_issues.extend(verify_case(case_id, output_row, request))

    verdict = "PASS" if not (evidence_issues or reasoning_issues or decision_issues) else "FAIL"
    return {
        "case_id": case_id,
        "verdict": verdict,
        "evidence_issues": evidence_issues,
        "reasoning_issues": reasoning_issues,
        "decision_issues": decision_issues,
        "tool_names": tool_names,
        "verification_pass": bool((trace or {}).get("verification", {}).get("pass")),
        "model_calls": int((trace or {}).get("token_usage", {}).get("calls") or 0),
        "judge": None,
    }


def re_time_window(text: str) -> bool:
    import re

    return bool(re.search(r"\d{2}:\d{2}\s*[–-]\s*\d{2}:\d{2}", text))


# ---------------------------------------------------------------------------
# Batched LLM judge
# ---------------------------------------------------------------------------

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "evidence": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "reasoning": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "decision": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
                    "reason": {"type": "string"},
                },
                "required": [
                    "case_id", "evidence", "reasoning", "decision", "verdict", "reason"
                ],
            },
        }
    },
    "required": ["verdicts"],
}


def _judge_case_payload(
    case_id: str,
    row: Dict[str, str],
    request: Dict[str, str],
    trace: Optional[Dict[str, Any]],
    dossier: Dict[str, Any],
) -> Dict[str, Any]:
    brief = dossier.get("brief", {})
    plan = {
        "allocations": json.loads(row.get("allocations_json") or "[]"),
        "unallocated_budget_usd": row.get("unallocated_budget_usd"),
        "decision_metrics": json.loads(row.get("decision_metrics_json") or "[]"),
        "creative_recommendations": json.loads(
            row.get("creative_recommendations_json") or "[]"
        ),
        "comparisons": json.loads(row.get("comparisons_json") or "[]"),
        "evidence_refs": json.loads(row.get("evidence_refs_json") or "[]"),
        "rationale": row.get("rationale"),
    }
    ad_ids = {
        str(item.get("ad_variant_id"))
        for key in ("allocations", "creative_recommendations")
        for item in plan[key]
        if item.get("ad_variant_id")
    }
    creative_evidence: Dict[str, Any] = {}
    if ad_ids:
        try:
            inspected = inspect_creatives(sorted(ad_ids), brief.get("as_of"))
            for ad_id, info in inspected.items():
                creative_evidence[ad_id] = {
                    "ad_copy": info.get("ad_copy"),
                    "cta": info.get("cta"),
                    "headline": info.get("headline"),
                    "on_screen_text": info.get("on_screen_text"),
                    "spoken_audio": info.get("spoken_audio"),
                    "visual_scenes": info.get("visual_scenes", []),
                    "offers_claims": info.get("offers_claims"),
                    "video_segments": info.get("video_segments", []),
                }
        except Exception:  # noqa: BLE001 - evidence is advisory for the judge
            creative_evidence = {}
    return {
        "case_id": case_id,
        "request": {
            "campaign_id": request.get("campaign_id"),
            "question": request.get("question"),
            "as_of": request.get("as_of"),
            "decision_deadline": request.get("decision_deadline"),
            "budget_usd": request.get("budget_usd"),
            "objective": request.get("objective"),
            "success_event": request.get("success_event"),
            "secondary_metric": request.get("secondary_metric"),
            "secondary_operator": request.get("secondary_operator"),
            "secondary_limit_pct": request.get("secondary_limit_pct"),
        },
        "evidence_facts": {
            "eligible_scope_ids": dossier.get("eligible_scope_ids", []),
            "reference_decision_metrics": dossier.get("reference_decision_metrics", []),
            "ad_limits": dossier.get("ad_limits", []),
            "ab_tests": dossier.get("ab_tests", []),
            "video_segments": dossier.get("video_segments", []),
            "peer_benchmarks": dossier.get("peer_benchmarks", []),
            "creative_evidence": creative_evidence,
            "campaign_brief_excerpt": str(dossier.get("campaign_brief_markdown", ""))[:1200],
        },
        "trace": {
            "status": (trace or {}).get("status"),
            "tools": list((trace or {}).get("tool_names") or []),
            "model_calls": int((trace or {}).get("token_usage", {}).get("calls") or 0),
            "verify_plan_pass": bool((trace or {}).get("verification", {}).get("pass")),
        },
        "plan": plan,
    }


async def judge_batch(
    batch: List[Tuple[str, Dict[str, str], Dict[str, str], Optional[Dict[str, Any]], Dict[str, Any]]]
) -> Dict[str, Dict[str, Any]]:
    if not LLM_CLIENT_AVAILABLE:
        return {
            case_id: {"verdict": "UNCERTAIN", "reason": "llm_client unavailable"}
            for case_id, *_ in batch
        }
    payload = [
        _judge_case_payload(case_id, row, request, trace, dossier)
        for case_id, row, request, trace, dossier in batch
    ]
    prompt = (
        "You are the evaluator for a marketing budget planning agent. Review "
        f"these {len(payload)} cases against the supplied evidence facts.\n\n"
        "For EACH case check:\n"
        "1. Evidence: the plan cites real dossier records (delivery, outcome, "
        "secondary, limit, comparison, video-segment, scope ids), uses only "
        "evidence on or before as_of, and does not fund peers or ineligible scopes.\n"
        "2. Reasoning: reported primary/secondary values, statuses, operators and "
        "limits match the reference_decision_metrics; meets_limit agrees; creative "
        "claims are grounded in the cited MM:SS–MM:SS window, image detail or copy; "
        "analyzed comparisons match recorded arms and report both arms' results; a "
        "proposed test states varied, held_fixed and a decision rule.\n"
        "3. Decision: every allocation is an eligible campaign ad/scope pair with "
        "confirmed evidence, budget math holds, spend/capacity caps hold, the "
        "secondary limit is not violated, and the rationale explains unallocated budget.\n\n"
        "Set the case verdict to PASS only when all three dimensions pass. Be "
        "strict but do not invent facts not present in the payload. Return one "
        "verdict per case in the same order.\n\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )

    last_error = ""
    for _attempt in range(2):
        try:
            result = await call_eval(
                contents=prompt,
                stage="eval",
                structured_schema=JUDGE_SCHEMA,
                temperature=0.0,
                max_output_tokens=8000,
            )
            parsed = parse_json_response(result.get("text", ""))
            verdicts = parsed.get("verdicts") if isinstance(parsed, dict) else parsed
            if isinstance(verdicts, list):
                mapped: Dict[str, Dict[str, Any]] = {}
                for item in verdicts:
                    if isinstance(item, dict) and item.get("case_id"):
                        mapped[str(item["case_id"])] = item
                if mapped:
                    for case_id, *_ in batch:
                        mapped.setdefault(
                            case_id,
                            {"verdict": "UNCERTAIN", "reason": "missing from judge batch"},
                        )
                    return mapped
            last_error = "judge response did not contain a verdicts array"
        except Exception as exc:  # noqa: BLE001 - judge is advisory
            last_error = f"{type(exc).__name__}: {exc}"
    return {
        case_id: {"verdict": "UNCERTAIN", "reason": f"judge error: {last_error}"}
        for case_id, *_ in batch
    }


async def run_judge(
    cases: List[Tuple[str, Dict[str, str], Dict[str, str], Optional[Dict[str, Any]], Dict[str, Any]]],
    concurrency: int = 3,
) -> Dict[str, Dict[str, Any]]:
    semaphore = asyncio.Semaphore(max(1, concurrency))
    batches = [
        cases[index:index + JUDGE_BATCH_SIZE]
        for index in range(0, len(cases), JUDGE_BATCH_SIZE)
    ]

    async def one(batch):
        async with semaphore:
            return await judge_batch(batch)

    results = await asyncio.gather(*[one(batch) for batch in batches], return_exceptions=True)
    merged: Dict[str, Dict[str, Any]] = {}
    for batch, result in zip(batches, results):
        if isinstance(result, Exception):
            for case_id, *_ in batch:
                merged[case_id] = {
                    "verdict": "UNCERTAIN",
                    "reason": f"batch error: {type(result).__name__}: {result}",
                }
        else:
            merged.update(result)
    print(f"[EVAL] judge batches: {len(batches)} ({JUDGE_BATCH_SIZE} cases per call)")
    return merged


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------

def build_evaluation_markdown(
    results: List[Dict[str, Any]],
    output_path: Path,
    audit: Dict[str, Any],
    judge_calls: int,
) -> str:
    passed = sum(1 for r in results if r["verdict"] == "PASS")
    judge_pass = sum(
        1 for r in results if (r.get("judge") or {}).get("verdict") == "PASS"
    )
    judge_fail = sum(
        1 for r in results if (r.get("judge") or {}).get("verdict") == "FAIL"
    )
    judge_uncertain = len(results) - judge_pass - judge_fail
    lines = [
        "# Agent evaluation",
        "",
        f"Source output: `{audit.get('path', output_path.name)}`  ",
        f"Cases scored: {len(results)}  ",
        f"Final verdicts: {passed} PASS / {len(results) - passed} FAIL  ",
        f"LLM judge verdicts: {judge_pass} PASS / {judge_fail} FAIL / "
        f"{judge_uncertain} UNCERTAIN ({judge_calls} batched calls)",
        "",
        "Checks per case:",
        "",
        "1. **Evidence** - the agent called `get_case_dossier`, `inspect_creatives`",
        "   and the local `verify_plan`, the trace completed, and the plan cites",
        "   real dossier record ids with a note on what each supports.",
        "2. **Reasoning** - every eligible campaign pair is reported with the",
        "   dossier's exact primary/secondary values, statuses, operators, limits",
        "   and `meets_limit`; video creative advice carries an `MM:SS–MM:SS`",
        "   window; analyzed comparisons name recorded arms and findings; proposed",
        "   tests state a decision rule.",
        "3. **Decision** - deterministic verifier: exact header, 500 unique case",
        "   ids, budget math, eligible/campaign-only placements, spend and capacity",
        "   caps, secondary limit, and compact UTF-8/LF JSON cells.",
        "",
        "## File audit",
        "",
        f"- rows: {audit.get('rows', 0)}",
        f"- unique case ids: {audit.get('unique_cases', 0)}",
        f"- bytes: {audit.get('bytes', 0)}",
        f"- issues: {len(audit.get('issues', []))}",
    ]
    for issue in audit.get("issues", [])[:25]:
        lines.append(f"  - {issue}")
    lines += [
        "",
        "## Verdicts",
        "",
        "| case_id | verdict | judge | evidence | reasoning | decision | model calls | notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for result in results:
        notes: List[str] = []
        for key in ("evidence_issues", "reasoning_issues", "decision_issues"):
            notes.extend(str(item) for item in result[key][:3])
        judge = result.get("judge") or {}
        if judge.get("verdict") in {"FAIL", "UNCERTAIN"} and judge.get("reason"):
            notes.append(f"judge {judge.get('verdict')}: {judge.get('reason')}")
        note = "; ".join(notes) if notes else "all checks passed"
        judge_label = judge.get("verdict", "n/a")
        evidence_label = judge.get("evidence", "n/a")
        reasoning_label = judge.get("reasoning", "n/a")
        decision_label = judge.get("decision", "n/a")
        lines.append(
            f"| {result['case_id']} | {result['verdict']} | {judge_label} | "
            f"{evidence_label} | {reasoning_label} | {decision_label} | "
            f"{result.get('model_calls', 0)} | {note} |"
        )
    lines.append("")
    return "\n".join(lines)


def _rates(model: str) -> Dict[str, float]:
    for name in sorted(MODEL_RATES, key=len, reverse=True):
        if model.startswith(name):
            return MODEL_RATES[name]
    return {"input": 0.0, "output": 0.0}


def build_usage_report(
    usage: List[Dict[str, Any]],
    case_count: int,
    output_name: str,
    input_name: str,
    creative_total: int,
    creative_calls: int,
    cached_assets: Optional[int] = None,
    newly_indexed: Optional[int] = None,
) -> str:
    by_model: Dict[str, Dict[str, float]] = {}
    stage_calls: Dict[str, int] = {}
    stage_tokens: Dict[str, Dict[str, int]] = {}
    totals = {
        "calls": 0,
        "prompt": 0,
        "candidates": 0,
        "thoughts": 0,
        "cost": 0.0,
    }

    for record in usage:
        model = record.get("model", "unknown")
        entry = by_model.setdefault(model, {
            "calls": 0, "prompt": 0, "candidates": 0, "thoughts": 0, "cost": 0.0,
        })
        prompt = int(record.get("prompt_token_count") or 0)
        candidates = int(record.get("candidates_token_count") or 0)
        thoughts = int(record.get("thoughts_token_count") or 0)
        rates = _rates(model)
        cost = (
            prompt / 1_000_000 * rates["input"]
            + (candidates + thoughts) / 1_000_000 * rates["output"]
        )
        entry["calls"] += 1
        entry["prompt"] += prompt
        entry["candidates"] += candidates
        entry["thoughts"] += thoughts
        entry["cost"] += cost

        totals["calls"] += 1
        totals["prompt"] += prompt
        totals["candidates"] += candidates
        totals["thoughts"] += thoughts
        totals["cost"] += cost

        stage = record.get("stage", "unknown")
        stage_calls[stage] = stage_calls.get(stage, 0) + 1
        stage_entry = stage_tokens.setdefault(stage, {
            "prompt": 0, "candidates": 0, "thoughts": 0,
        })
        stage_entry["prompt"] += prompt
        stage_entry["candidates"] += candidates
        stage_entry["thoughts"] += thoughts

    total_tokens = totals["prompt"] + totals["candidates"] + totals["thoughts"]
    cases = max(1, case_count)
    if cached_assets is None:
        cached_assets = max(0, creative_total - creative_calls)
    if newly_indexed is None:
        newly_indexed = max(0, creative_total - cached_assets)
    lines = [
        "# Token usage and cost",
        "",
        f"Final scored run: `{input_name}` -> `{output_name}` ({case_count} cases).  ",
        "Model provider: Google AI Studio (`google-genai`).  ",
        "Pricing (USD per 1M tokens): "
        + "; ".join(
            f"{name} ${rates['input']:.2f} input / ${rates['output']:.2f} output"
            for name, rates in MODEL_RATES.items()
        )
        + ".",
        "",
        "## Calls by stage",
        "",
        "| stage | calls | input tokens | output tokens | thought tokens |",
        "| --- | --- | --- | --- | --- |",
    ]
    for stage, calls in sorted(stage_calls.items()):
        entry = stage_tokens[stage]
        lines.append(
            f"| {stage} | {calls} | {entry['prompt']} | "
            f"{entry['candidates']} | {entry['thoughts']} |"
        )

    lines += [
        "",
        "## Per-model breakdown",
        "",
        "| model | calls | input tokens | output tokens | thought tokens | cost (USD) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for model, entry in sorted(by_model.items()):
        lines.append(
            f"| {model} | {int(entry['calls'])} | {int(entry['prompt'])} | "
            f"{int(entry['candidates'])} | {int(entry['thoughts'])} | "
            f"${entry['cost']:.6f} |"
        )

    lines += [
        "",
        "## Totals",
        "",
        "| metric | value |",
        "| --- | --- |",
        f"| model calls | {totals['calls']} |",
        f"| input tokens | {totals['prompt']} |",
        f"| output tokens | {totals['candidates']} |",
        f"| thought tokens | {totals['thoughts']} |",
        f"| total tokens | {total_tokens} |",
        f"| average input tokens per request | {totals['prompt'] / cases:.1f} |",
        f"| average output tokens per request | {totals['candidates'] / cases:.1f} |",
        f"| average tokens per request | {total_tokens / cases:.1f} |",
        f"| estimated total cost | ${totals['cost']:.6f} |",
        f"| estimated cost per request | ${totals['cost'] / cases:.6f} |",
        "",
        "## Creative index",
        "",
        f"- media assets in the index: {creative_total}",
        f"- reused from the pre-run cache: {cached_assets}",
        f"- newly indexed in this run: {newly_indexed} assets via "
        f"{creative_calls} creative model call(s)",
        "- each newly indexed asset used one multimodal call with max_output_tokens=1400",
        "- a multi-image carousel group can require more than one call for its",
        "  constituent media paths",
        "",
        "## Notes",
        "",
        "- The usage log was cleared immediately before the full creative indexing",
        "  and scored run, so these totals cover creative indexing, every agent",
        "  turn, the batched evaluator judge, and any retry calls from the final run.",
        "- Agent calls include clean two-call cases and any repair/retry turns.",
        "- Averages divide by the number of scored requests in the run (500).",
        "- Estimated cost uses the published December 2026 per-token rates above.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate agent output and usage")
    parser.add_argument("--input", default=str(REPO_ROOT / "dataset" / "marketing_requests.csv"))
    parser.add_argument("--output", default=str(REPO_ROOT / "output.csv"))
    parser.add_argument("--traces", default=str(TRACES_DIR))
    parser.add_argument("--evaluation-md", default=str(EVAL_DIR / "evaluation.md"))
    parser.add_argument("--usage-report", default=str(EVAL_DIR / "usage_report.md"))
    parser.add_argument("--judge", dest="judge", action="store_true", default=True)
    parser.add_argument("--no-judge", dest="judge", action="store_false")
    parser.add_argument("--judge-concurrency", type=int, default=3)
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.is_absolute() and not input_path.is_file():
        input_path = (REPO_ROOT / input_path).resolve()
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = (REPO_ROOT / output_path).resolve()

    requests = load_requests_from(input_path)
    case_ids = list(requests)
    header, rows = load_output(output_path)
    if header != OUTPUT_COLUMNS:
        print(f"[WARN] header mismatch: {header}")

    audit = audit_output_file(output_path, case_ids)
    audit["path"] = str(output_path)
    traces = load_traces(Path(args.traces))

    results: List[Dict[str, Any]] = []
    judge_cases: List[Tuple[str, Dict[str, str], Dict[str, str], Optional[Dict[str, Any]], Dict[str, Any]]] = []
    for case_id in case_ids:
        row = rows.get(case_id)
        request = requests[case_id]
        if row is None:
            row = {column: "" for column in OUTPUT_COLUMNS}
            row["case_id"] = case_id
        dossier = build_dossier(case_id)
        file_issues = [
            issue for issue in audit["issues"]
            if not issue.startswith("header mismatch")
            and not issue.startswith("missing case ids")
            and not issue.startswith("unexpected case ids")
            and not issue.startswith("duplicate case_id")
            and str(row.get("case_id")) in issue
        ]
        result = evaluate_case(
            case_id, row, request, traces.get(case_id), dossier, file_issues
        )
        results.append(result)
        judge_cases.append((case_id, row, request, traces.get(case_id), dossier))

    judge_calls = 0
    if args.judge:
        judge_results = asyncio.run(
            run_judge(judge_cases, concurrency=args.judge_concurrency)
        )
        judge_calls = (len(judge_cases) + JUDGE_BATCH_SIZE - 1) // JUDGE_BATCH_SIZE
        for result in results:
            judge = judge_results.get(result["case_id"], {})
            result["judge"] = judge
            if judge.get("verdict") == "FAIL" and result["verdict"] == "PASS":
                result["verdict"] = "FAIL"
                result["reasoning_issues"].append(
                    "judge: " + str(judge.get("reason", "failed review"))
                )

    evaluation_md = build_evaluation_markdown(results, output_path, audit, judge_calls)
    Path(args.evaluation_md).write_text(evaluation_md, encoding="utf-8", newline="\n")

    usage = load_usage()
    creative_total = 0
    if CREATIVE_INDEX_PATH.is_file():
        try:
            creative_total = len(json.loads(CREATIVE_INDEX_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            creative_total = 0
    creative_calls = sum(1 for record in usage if record.get("stage") == "creative")
    cached_assets = None
    newly_indexed = None
    meta_path = CODE_DIR / "cache" / "index_run_meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            cached_assets = int(meta.get("cached_before_run"))
            newly_indexed = int(meta.get("newly_indexed"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            cached_assets = None
            newly_indexed = None
    usage_md = build_usage_report(
        usage,
        len(results),
        output_path.name,
        input_path.name,
        creative_total,
        creative_calls,
        cached_assets,
        newly_indexed,
    )
    Path(args.usage_report).write_text(usage_md, encoding="utf-8", newline="\n")

    passed = sum(1 for r in results if r["verdict"] == "PASS")
    judge_fail = sum(
        1 for r in results if (r.get("judge") or {}).get("verdict") == "FAIL"
    )
    print(f"[EVAL] {passed}/{len(results)} cases passed; judge FAIL={judge_fail}")
    print(f"[EVAL] wrote {args.evaluation_md}")
    print(f"[EVAL] wrote {args.usage_report}")


if __name__ == "__main__":
    main()
