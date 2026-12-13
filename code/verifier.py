#!/usr/bin/env python3
"""
Deterministic verifier for the marketing plan output CSV.

Checks, per case:
  * header matches the published output contract exactly
  * case_id coverage against the requests CSV that contains those cases
  * each ``_json`` cell is a compact array of objects with required keys
  * round(sum(allocation_usd) + unallocated_budget_usd, 2) == round(budget, 2)
  * every funded ad is a campaign ad delivered in an eligible case scope
  * scope spend caps, ad spend caps and remaining capacity are respected
  * the secondary metric limit is not violated on funded placements
  * ``meets_limit`` agrees with the reported value and limit
  * comparisons and evidence references are well formed

Usage:
    python code/verifier.py [output.csv]
"""

from __future__ import annotations

import csv
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
DATASET_DIR = CODE_DIR.parent / "dataset"

OUTPUT_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

REQUESTS_CSVS = [
    DATASET_DIR / "marketing_requests.csv",
    DATASET_DIR / "sample_marketing_requests.csv",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def safe_json_parse(value: Optional[str]) -> Any:
    if value is None or not str(value).strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _connect(name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(DATASET_DIR / name))
    conn.row_factory = sqlite3.Row
    return conn


def load_requests() -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    for path in REQUESTS_CSVS:
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                merged[row["case_id"]] = row
    return merged


def load_output(path: Path) -> Tuple[List[str], Dict[str, Dict[str, str]]]:
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        header = list(reader.fieldnames or [])
        rows = {row["case_id"]: row for row in reader if row.get("case_id")}
    return header, rows


# ---------------------------------------------------------------------------
# Per-case verification
# ---------------------------------------------------------------------------

def verify_case(
    case_id: str,
    row: Dict[str, str],
    request: Dict[str, str],
) -> List[str]:
    issues: List[str] = []

    budget = float(request.get("budget_usd") or 0)
    campaign_id = request.get("campaign_id", "")
    cutoff = (request.get("as_of") or "")[:10]
    objective = (request.get("objective") or "").strip()
    secondary_metric = (request.get("secondary_metric") or "").strip()
    secondary_operator = (request.get("secondary_operator") or "<=").strip()
    secondary_limit = request.get("secondary_limit_pct")
    secondary_limit = float(secondary_limit) if secondary_limit not in (None, "") else None

    # -- JSON cells ----------------------------------------------------------
    parsed: Dict[str, Any] = {}
    for field in (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    ):
        value = safe_json_parse(row.get(field))
        if value is None:
            issues.append(f"{field}: not valid JSON")
            parsed[field] = []
            continue
        if not isinstance(value, list):
            issues.append(f"{field}: must be a JSON array")
            parsed[field] = []
            continue
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                issues.append(f"{field}[{idx}]: must be an object")
        parsed[field] = [i for i in value if isinstance(i, dict)]

    required_keys = {
        "allocations_json": ["ad_variant_id", "scope", "allocation_usd"],
        "decision_metrics_json": ["ad_variant_id", "scope", "primary", "secondary"],
        "creative_recommendations_json": ["element", "proposed_change"],
        "comparisons_json": ["status", "comparison_id", "arms", "varied", "held_fixed"],
        "evidence_refs_json": ["source_id", "detail"],
    }
    for field, keys in required_keys.items():
        for idx, item in enumerate(parsed[field]):
            for key in keys:
                if key not in item:
                    issues.append(f"{field}[{idx}]: missing '{key}'")

    if not str(row.get("rationale", "")).strip():
        issues.append("rationale: empty")

    # -- reference data ------------------------------------------------------
    conn = _connect("case_scopes.sqlite")
    try:
        scopes = {
            r["scope_id"]: dict(r)
            for r in conn.execute("SELECT * FROM case_scopes WHERE case_id = ?", (case_id,))
        }
    finally:
        conn.close()
    if not scopes:
        issues.append("no case_scopes rows for this case_id")

    conn = _connect("ads.sqlite")
    try:
        campaign_ads = {
            r["ad_id"]: dict(r)
            for r in conn.execute("SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,))
        }
    finally:
        conn.close()

    conn = _connect("delivery_report.sqlite")
    try:
        deliveries = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM delivery_report WHERE delivery_date <= ?", (cutoff,)
            )
        ]
    finally:
        conn.close()
    delivered_pairs = {(d["ad_id"], d["scope_id"]) for d in deliveries}
    delivered_ids = {d["delivery_id"] for d in deliveries}

    conn = _connect("ad_limits.sqlite")
    try:
        limits = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM ad_limits WHERE reported_on <= ? AND effective_on <= ?",
                (cutoff, cutoff),
            )
        ]
    finally:
        conn.close()
    latest_limit: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for limit in sorted(limits, key=lambda r: (r["effective_on"], r["reported_on"])):
        latest_limit[(limit["ad_id"], limit["scope_id"])] = limit

    conn = _connect("secondary_reports.sqlite")
    try:
        secondary_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM secondary_reports WHERE reported_on <= ? "
                "ORDER BY reported_on DESC",
                (cutoff,),
            )
        ]
    finally:
        conn.close()
    latest_secondary: Dict[str, Dict[str, Any]] = {}
    for report in secondary_rows:
        if report["metric"] != secondary_metric:
            continue
        latest_secondary.setdefault(report["delivery_id"], report)
    pair_counts: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for delivery in deliveries:
        report = latest_secondary.get(delivery["delivery_id"])
        if not report:
            continue
        entry = pair_counts.setdefault(
            (delivery["ad_id"], delivery["scope_id"]),
            {"numerator": 0, "denominator": 0, "pending": False, "seen": False},
        )
        if report.get("denominator") is None:
            continue
        entry["seen"] = True
        entry["denominator"] += report.get("denominator") or 0
        if report.get("numerator") is None:
            entry["pending"] = True
        else:
            entry["numerator"] += report["numerator"]

    # -- allocations ---------------------------------------------------------
    allocations = parsed["allocations_json"]
    allocated_sum = 0.0
    funded_pairs = set()
    for idx, alloc in enumerate(allocations):
        ad_id = alloc.get("ad_variant_id")
        scope = alloc.get("scope") or {}
        scope_id = scope.get("scope_id") if isinstance(scope, dict) else None
        try:
            amount = float(alloc.get("allocation_usd"))
        except (TypeError, ValueError):
            issues.append(f"allocations_json[{idx}]: allocation_usd is not numeric")
            continue
        if not ad_id or not scope_id:
            issues.append(f"allocations_json[{idx}]: missing ad_variant_id/scope_id")
            continue
        if amount <= 0:
            issues.append(f"allocations_json[{idx}]: allocation_usd must be positive")
        allocated_sum += amount
        funded_pairs.add((ad_id, scope_id))

        ad = campaign_ads.get(ad_id)
        if ad is None:
            issues.append(f"allocation {ad_id}: not an ad in {campaign_id}")
        elif ad.get("ad_source") != "campaign":
            issues.append(f"allocation {ad_id}: peer ads cannot be funded")

        scope = scopes.get(scope_id)
        if scope is None:
            issues.append(f"allocation {ad_id}: scope {scope_id} is not a case scope")
        elif scope.get("eligible") != 1:
            issues.append(f"allocation {ad_id}: scope {scope_id} is not eligible")

        if (ad_id, scope_id) not in delivered_pairs:
            issues.append(f"allocation {ad_id}/{scope_id}: no delivery on or before as_of")

        cap_values: List[float] = []
        if scope and scope.get("max_spend_usd") is not None:
            cap_values.append(float(scope["max_spend_usd"]))
        limit = latest_limit.get((ad_id, scope_id))
        if limit:
            if limit.get("max_spend_usd") is not None:
                cap_values.append(float(limit["max_spend_usd"]))
            if limit.get("remaining_capacity") is not None:
                # Convert unit capacity to dollars using the observed cost per outcome.
                pair_deliveries = [
                    d["delivery_id"]
                    for d in deliveries
                    if d["ad_id"] == ad_id and d["scope_id"] == scope_id
                ]
                spend = sum(
                    float(d["spend_usd"])
                    for d in deliveries
                    if d["ad_id"] == ad_id and d["scope_id"] == scope_id
                )
                conn = _connect("outcome_reports.sqlite")
                try:
                    if pair_deliveries:
                        marks = ",".join("?" * len(pair_deliveries))
                        outcome_rows = [
                            dict(r)
                            for r in conn.execute(
                                f"SELECT delivery_id, count FROM outcome_reports "
                                f"WHERE delivery_id IN ({marks}) AND reported_on <= ? "
                                "AND event = ? ORDER BY reported_on DESC",
                                [*pair_deliveries, cutoff, request.get("success_event", "")],
                            )
                        ]
                    else:
                        outcome_rows = []
                finally:
                    conn.close()
                latest_counts: Dict[str, int] = {}
                for row in outcome_rows:
                    latest_counts.setdefault(row["delivery_id"], row["count"] or 0)
                total_outcomes = sum(latest_counts.values())
                if total_outcomes:
                    cpo = spend / total_outcomes
                    cap_values.append(float(limit["remaining_capacity"]) * cpo)
        if cap_values and amount > min(cap_values) + 0.01:
            issues.append(
                f"allocation {ad_id}/{scope_id}: ${amount:.2f} exceeds cap "
                f"${min(cap_values):.2f}"
            )

        counts = pair_counts.get((ad_id, scope_id))
        if (
            counts
            and counts["seen"]
            and not counts["pending"]
            and counts["denominator"]
            and secondary_limit is not None
        ):
            rate = 100.0 * counts["numerator"] / counts["denominator"]
            fails = rate > secondary_limit if secondary_operator == "<=" else rate < secondary_limit
            if fails:
                issues.append(
                    f"allocation {ad_id}/{scope_id}: {secondary_metric} {rate:.2f} "
                    f"violates {secondary_operator} {secondary_limit}"
                )

    # -- budget math ---------------------------------------------------------
    allocated_sum = round(allocated_sum, 2)
    try:
        unallocated = float(row["unallocated_budget_usd"])
    except (TypeError, ValueError):
        issues.append("unallocated_budget_usd is not numeric")
        unallocated = 0.0
    if round(allocated_sum + unallocated, 2) != round(budget, 2):
        issues.append(
            f"budget math: allocated {allocated_sum:.2f} + unallocated "
            f"{unallocated:.2f} != budget {budget:.2f}"
        )
    if unallocated < -0.01:
        issues.append("unallocated_budget_usd is negative")

    # -- decision metrics ----------------------------------------------------
    metrics = parsed["decision_metrics_json"]
    covered = set()
    for idx, metric in enumerate(metrics):
        scope = metric.get("scope") or {}
        scope_id = scope.get("scope_id") if isinstance(scope, dict) else None
        ad_id = metric.get("ad_variant_id")
        if ad_id and scope_id:
            covered.add((ad_id, scope_id))
        primary = metric.get("primary") or {}
        secondary = metric.get("secondary") or {}
        if not isinstance(primary, dict) or not isinstance(secondary, dict):
            issues.append(f"decision_metrics_json[{idx}]: primary/secondary must be objects")
            continue
        for key in ("name", "value", "unit", "status"):
            if key not in primary:
                issues.append(f"decision_metrics_json[{idx}].primary missing '{key}'")
        for key in ("name", "value", "unit", "status", "operator", "limit", "meets_limit"):
            if key not in secondary:
                issues.append(f"decision_metrics_json[{idx}].secondary missing '{key}'")

        value, limit = secondary.get("value"), secondary.get("limit")
        operator = secondary.get("operator", "<=")
        meets = secondary.get("meets_limit")
        if value is not None and limit is not None and meets is not None:
            expected = value >= limit if operator == ">=" else value <= limit
            if bool(meets) != bool(expected):
                issues.append(
                    f"decision_metrics_json[{idx}]: meets_limit={meets} contradicts "
                    f"{value} {operator} {limit}"
                )
        if secondary.get("status") not in {
            "confirmed", "pending", "unavailable", "partial_window", "projected"
        }:
            issues.append(f"decision_metrics_json[{idx}]: invalid secondary status")
        _ = objective

    for pair in funded_pairs:
        if pair not in covered:
            issues.append(f"decision_metrics_json: funded pair {pair[0]}/{pair[1]} not reported")

    # Every eligible campaign ad/scope pair with in-cutoff evidence must be
    # reported, so losing and pending placements are visible too.
    conn = _connect("delivery_report.sqlite")
    try:
        evidence_pairs = {
            (d["ad_id"], d["scope_id"])
            for d in conn.execute(
                "SELECT ad_id, scope_id FROM delivery_report WHERE delivery_date <= ?",
                (cutoff,),
            )
        }
    finally:
        conn.close()
    eligible_pairs = set()
    for scope_id, scope in scopes.items():
        if scope.get("eligible") != 1:
            continue
        for ad_id, ad in campaign_ads.items():
            if ad.get("ad_source") == "campaign" and (ad_id, scope_id) in evidence_pairs:
                eligible_pairs.add((ad_id, scope_id))
    for pair in sorted(eligible_pairs - covered):
        issues.append(
            f"decision_metrics_json: eligible pair {pair[0]}/{pair[1]} not reported"
        )

    # -- comparisons ---------------------------------------------------------
    conn = _connect("ab_tests.sqlite")
    try:
        known_comparisons = {
            r["comparison_id"]
            for r in conn.execute("SELECT DISTINCT comparison_id FROM ab_tests")
        }
    finally:
        conn.close()
    for idx, comp in enumerate(parsed["comparisons_json"]):
        status = comp.get("status")
        if status == "analyzed":
            if comp.get("comparison_id") not in known_comparisons:
                issues.append(
                    f"comparisons_json[{idx}]: unknown comparison_id "
                    f"{comp.get('comparison_id')}"
                )
            if not comp.get("finding"):
                issues.append(f"comparisons_json[{idx}]: analyzed entry needs a finding")
        elif status == "proposed":
            if not comp.get("decision_rule"):
                issues.append(f"comparisons_json[{idx}]: proposed entry needs decision_rule")
        else:
            issues.append(f"comparisons_json[{idx}]: invalid status {status!r}")
        for key in ("arms", "varied", "held_fixed"):
            if not isinstance(comp.get(key), list):
                issues.append(f"comparisons_json[{idx}].{key} must be a list")
        if status == "analyzed" and not comp.get("finding"):
            issues.append(f"comparisons_json[{idx}]: missing finding")

    # -- evidence ------------------------------------------------------------
    if not parsed["evidence_refs_json"]:
        issues.append("evidence_refs_json: empty (cite the sources used)")

    # Delivered-id cross checks for cited evidence are intentionally loose:
    # peers and campaign briefs are also valid citations.
    for idx, ref in enumerate(parsed["evidence_refs_json"]):
        source_id = str(ref.get("source_id", ""))
        if source_id.startswith("delivery_") and source_id not in delivered_ids:
            issues.append(f"evidence_refs_json[{idx}]: unknown delivery id {source_id}")

    return issues


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def run_verifier(output_path: str | Path) -> Dict[str, Any]:
    """Verify a CSV against the contract. Returns a structured report."""
    path = Path(output_path)
    header, rows = load_output(path)
    requests = load_requests()

    issues: List[str] = []
    if header != OUTPUT_COLUMNS:
        issues.append(f"header mismatch: expected {OUTPUT_COLUMNS}, got {header}")

    per_case: Dict[str, List[str]] = {}
    for case_id, row in rows.items():
        request = requests.get(case_id)
        if request is None:
            issues.append(f"{case_id}: not found in any requests CSV")
            per_case[case_id] = ["unknown case_id"]
            continue
        case_issues = verify_case(case_id, row, request)
        per_case[case_id] = case_issues
        issues.extend(f"{case_id}: {issue}" for issue in case_issues)

    passed = sum(1 for case_issues in per_case.values() if not case_issues)
    return {
        "path": str(path),
        "rows": len(rows),
        "cases": len(per_case),
        "passed": passed,
        "issues": issues,
        "per_case": per_case,
    }


def main() -> None:
    output_path = sys.argv[1] if len(sys.argv) > 1 else "output.csv"
    report = run_verifier(output_path)

    print(f"VERIFIER FILE: {report['path']}")
    for case_id in sorted(report["per_case"]):
        case_issues = report["per_case"][case_id]
        status = "PASS" if not case_issues else "FAIL"
        print(f"VERIFIER CASE {case_id}: {status}")
        for issue in case_issues:
            print(f"  - {issue}")
    print(
        f"VERIFIER SUMMARY: {report['passed']}/{report['cases']} cases passed "
        f"({len(report['issues'])} issues)"
    )


if __name__ == "__main__":
    main()
