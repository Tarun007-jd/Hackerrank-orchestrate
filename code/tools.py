#!/usr/bin/env python3
"""
Tools exposed to the Gemini planning agent.

``get_case_dossier``   - strict, cutoff-aware evidence bundle for one case
``inspect_creatives``  - cached multimodal creative analysis + video segments
``verify_plan``        - deterministic contract / budget / eligibility checker

Scoping rules implemented here
------------------------------
* ``case_scopes`` is read with ``WHERE case_id = ?`` (never the whole table).
* ``delivery_report``, ``outcome_reports``, ``secondary_reports``,
  ``ad_limits``, ``ab_tests`` and ``video_segment_metrics`` are restricted to
  the case's own scope ids / delivery ids, plus peer rows whose ad belongs to
  the same ``campaign_id`` in ``ads.sqlite``.
* Every table is filtered to rows dated on or before the case ``as_of``.
* The Markdown campaign brief matched by Campaign ID is included verbatim.
* Primary / secondary metrics, statuses, limits and caps are pre-computed so
  the model reasons over exact numbers instead of doing arithmetic.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
DATASET_DIR = CODE_DIR.parent / "dataset"

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from creative_indexer import (  # noqa: E402
    get_analysis_for_ad,
    get_media_path_for_ad,
    load_creative_index,
)

REQUESTS_CSVS = [
    DATASET_DIR / "marketing_requests.csv",
    DATASET_DIR / "sample_marketing_requests.csv",
]
CAMPAIGN_BRIEFS_DIR = DATASET_DIR / "campaign_briefs"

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


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _connect(db_name: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(DATASET_DIR / db_name))
    conn.row_factory = sqlite3.Row
    return conn


def _clip(value: Any, limit: int = 600) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[: limit - 1] + "…"
    return value


def _round(value: Optional[float], ndigits: int = 2) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), ndigits)


def _fmt_ms(ms: Optional[int]) -> Optional[str]:
    if ms is None:
        return None
    total = int(ms) // 1000
    return f"{total // 60:02d}:{total % 60:02d}"


def _window_label(start_ms: Optional[int], end_ms: Optional[int]) -> Optional[str]:
    start, end = _fmt_ms(start_ms), _fmt_ms(end_ms)
    if start is None or end is None:
        return None
    return f"{start}–{end}"


def _parse_date(value: Optional[str]) -> Optional[str]:
    """Return the ISO date string when it parses, else None."""
    if not value:
        return None
    return str(value)[:10]


def _on_or_before(value: Optional[str], cutoff: str) -> bool:
    parsed = _parse_date(value)
    return parsed is not None and parsed <= cutoff


# ---------------------------------------------------------------------------
# Request loading (both CSVs)
# ---------------------------------------------------------------------------

_requests_cache: Optional[Dict[str, Dict[str, str]]] = None


def load_requests(force: bool = False) -> Dict[str, Dict[str, str]]:
    """Merge every provided requests CSV into one case_id -> row map."""
    global _requests_cache
    if _requests_cache is not None and not force:
        return _requests_cache

    merged: Dict[str, Dict[str, str]] = {}
    for path in REQUESTS_CSVS:
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                merged[row["case_id"]] = row
    _requests_cache = merged
    return merged


# ---------------------------------------------------------------------------
# Campaign brief
# ---------------------------------------------------------------------------

_brief_cache: Dict[str, str] = {}


def campaign_brief_text(campaign_id: str) -> str:
    """Return the Markdown brief whose Campaign ID matches ``campaign_id``."""
    if campaign_id in _brief_cache:
        return _brief_cache[campaign_id]
    if not CAMPAIGN_BRIEFS_DIR.is_dir():
        return ""
    for path in sorted(CAMPAIGN_BRIEFS_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        found = re.search(r"Campaign ID[^A-Za-z0-9]*(campaign_\d+)", text)
        if found and found.group(1) == campaign_id:
            _brief_cache[campaign_id] = text
            return text
        # Fall back to a plain mention anywhere in the file.
        if campaign_id in text:
            _brief_cache[campaign_id] = text
            return text
    _brief_cache[campaign_id] = ""
    return ""


# ---------------------------------------------------------------------------
# Status derivation
# ---------------------------------------------------------------------------

def _outcome_status(
    count: Optional[int], stage: Optional[str], settles_on: Optional[str], cutoff: str
) -> str:
    if count is None:
        if settles_on and settles_on > cutoff:
            return "pending"
        return "unavailable"
    if (stage or "") == "outcome":
        return "confirmed"
    if settles_on and settles_on > cutoff:
        return "partial_window"
    return "confirmed"


def _secondary_status(
    numerator: Optional[int],
    denominator: Optional[int],
    settles_on: Optional[str],
    cutoff: str,
) -> str:
    if denominator is None or denominator == 0:
        return "unavailable"
    if numerator is None:
        if settles_on and settles_on > cutoff:
            return "pending"
        return "unavailable"
    if settles_on and settles_on > cutoff:
        return "partial_window"
    return "confirmed"


def _rate(numerator: Optional[int], denominator: Optional[int]) -> Optional[float]:
    if numerator is None or denominator in (None, 0):
        return None
    return _round(100.0 * numerator / denominator)


def _meets_limit(
    value: Optional[float], operator: str, limit: Optional[float]
) -> Optional[bool]:
    if value is None or limit is None:
        return None
    if operator == ">=":
        return value >= limit
    return value <= limit


def _primary_value(
    objective: str,
    spend: Optional[float],
    outcomes: Optional[float],
    outcome_value_usd: float,
) -> Optional[float]:
    if outcomes is None or outcomes <= 0:
        return None
    if objective == "net_value":
        return _round(outcomes * outcome_value_usd - (spend or 0.0))
    if objective == "max_confirmed_outcomes":
        return _round(outcomes)
    return _round((spend or 0.0) / outcomes)


def _primary_unit(objective: str) -> str:
    return "count" if objective == "max_confirmed_outcomes" else "USD"


def decision_metric_entry(metric: Dict[str, Any]) -> Dict[str, Any]:
    """Turn one ``ad_scope_metrics`` record into a ``decision_metrics`` entry."""
    return {
        "ad_variant_id": metric["ad_id"],
        "scope": {"scope_id": metric["scope_id"]},
        "primary": {
            "name": metric["primary_name"],
            "value": metric["primary_value"],
            "unit": metric.get("primary_unit") or _primary_unit(metric["primary_name"]),
            "status": metric["primary_status"],
        },
        "secondary": {
            "name": metric["secondary_name"],
            "value": metric["secondary_value"],
            "unit": metric.get("secondary_unit") or (
                "percent" if metric["secondary_name"] else None
            ),
            "status": metric["secondary_status"],
            "operator": metric["secondary_operator"],
            "limit": metric["secondary_limit"],
            "meets_limit": metric["meets_secondary_limit"],
        },
    }


# ---------------------------------------------------------------------------
# Dossier construction
# ---------------------------------------------------------------------------

def _latest(rows: Iterable[sqlite3.Row], key) -> Dict[Any, Dict[str, Any]]:
    """Keep the latest row per key, assuming rows are ordered newest first."""
    latest: Dict[Any, Dict[str, Any]] = {}
    for row in rows:
        k = key(row)
        if k not in latest:
            latest[k] = dict(row)
    return latest


def candidate_ad_ids(case_id: str) -> List[str]:
    """Campaign ads (client and peer) the case could ever need to inspect."""
    request = load_requests().get(case_id)
    if request is None:
        return []
    conn = _connect("ads.sqlite")
    try:
        rows = conn.execute(
            "SELECT ad_id FROM ads WHERE campaign_id = ? ORDER BY ad_id",
            (request.get("campaign_id", ""),),
        ).fetchall()
    finally:
        conn.close()
    return [row["ad_id"] for row in rows]


def build_dossier(case_id: str) -> Dict[str, Any]:
    """Build the deterministic cutoff-aware evidence dossier for one case."""
    requests = load_requests()
    request = requests.get(case_id)
    if request is None:
        return {"error": f"Unknown case_id: {case_id}"}

    campaign_id = request.get("campaign_id", "")
    cutoff = _parse_date(request.get("as_of")) or ""
    budget = float(request.get("budget_usd") or 0)
    objective = (request.get("objective") or "cost_per_outcome").strip()
    success_event = (request.get("success_event") or "").strip()
    outcome_value = float(request.get("outcome_value_usd") or 0)
    secondary_metric = (request.get("secondary_metric") or "").strip()
    secondary_operator = (request.get("secondary_operator") or "<=").strip()
    secondary_limit = request.get("secondary_limit_pct")
    secondary_limit = float(secondary_limit) if secondary_limit not in (None, "") else None
    decision_deadline = _parse_date(request.get("decision_deadline"))

    # -- ads for this campaign ------------------------------------------------
    conn = _connect("ads.sqlite")
    try:
        ad_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,)
        )]
    finally:
        conn.close()
    ads_info = {a["ad_id"]: a for a in ad_rows}
    client_ad_ids = {a["ad_id"] for a in ad_rows if a["ad_source"] == "campaign"}
    peer_ad_ids = {a["ad_id"] for a in ad_rows if a["ad_source"] == "peer"}

    # -- case scopes (strict) -------------------------------------------------
    conn = _connect("case_scopes.sqlite")
    try:
        scope_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,)
        )]
    finally:
        conn.close()
    case_scopes = {s["scope_id"]: s for s in scope_rows}
    eligible_scopes = {k: v for k, v in case_scopes.items() if v.get("eligible") == 1}
    ineligible_scopes = {k: v for k, v in case_scopes.items() if v.get("eligible") == 0}

    # -- deliveries: case scopes + peer ads of the same campaign -------------
    scope_ids = sorted(case_scopes)
    scope_marks = ",".join("?" * len(scope_ids)) if scope_ids else "''"
    conn = _connect("delivery_report.sqlite")
    try:
        if peer_ad_ids:
            peer_marks = ",".join("?" * len(peer_ad_ids))
            sql = (
                "SELECT * FROM delivery_report WHERE delivery_date <= ? AND ("
                f"scope_id IN ({scope_marks}) OR ad_id IN ({peer_marks}))"
            )
            params: List[Any] = [cutoff, *scope_ids, *sorted(peer_ad_ids)]
        else:
            sql = (
                "SELECT * FROM delivery_report WHERE delivery_date <= ? AND "
                f"scope_id IN ({scope_marks})"
            )
            params = [cutoff, *scope_ids]
        delivery_rows = [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()

    delivery_ids = [d["delivery_id"] for d in delivery_rows]
    delivery_by_id = {d["delivery_id"]: d for d in delivery_rows}
    marks = ",".join("?" * len(delivery_ids)) if delivery_ids else "''"

    # -- outcome reports ------------------------------------------------------
    conn = _connect("outcome_reports.sqlite")
    try:
        outcome_rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM outcome_reports WHERE reported_on <= ? "
            f"AND delivery_id IN ({marks}) ORDER BY reported_on DESC",
            [cutoff, *delivery_ids],
        )]
    finally:
        conn.close()
    latest_outcome = _latest(outcome_rows, lambda r: (r["delivery_id"], r["event"]))

    # -- secondary reports ----------------------------------------------------
    conn = _connect("secondary_reports.sqlite")
    try:
        if secondary_metric:
            secondary_rows = [dict(r) for r in conn.execute(
                f"SELECT * FROM secondary_reports WHERE reported_on <= ? "
                f"AND delivery_id IN ({marks}) AND metric = ? "
                "ORDER BY reported_on DESC",
                [cutoff, *delivery_ids, secondary_metric],
            )]
        else:
            secondary_rows = []
    finally:
        conn.close()
    latest_secondary = _latest(secondary_rows, lambda r: r["delivery_id"])

    # -- ad limits ------------------------------------------------------------
    campaign_ad_ids = sorted(ads_info)
    ad_marks = ",".join("?" * len(campaign_ad_ids)) if campaign_ad_ids else "''"
    conn = _connect("ad_limits.sqlite")
    try:
        limit_rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM ad_limits WHERE reported_on <= ? AND effective_on <= ? "
            f"AND scope_id IN ({scope_marks}) AND ad_id IN ({ad_marks}) "
            "ORDER BY effective_on DESC, reported_on DESC",
            [cutoff, cutoff, *scope_ids, *campaign_ad_ids],
        )]
    finally:
        conn.close()
    ad_limits = {}
    for row in limit_rows:
        ad_limits.setdefault((row["ad_id"], row["scope_id"]), row)
    public_ad_limits = [
        {
            "limit_id": r["limit_id"],
            "ad_id": r["ad_id"],
            "scope_id": r["scope_id"],
            "max_spend_usd": r["max_spend_usd"],
            "remaining_capacity": r["remaining_capacity"],
            "effective_on": r["effective_on"],
            "reported_on": r["reported_on"],
            "reason": r["reason"],
        }
        for r in ad_limits.values()
    ]

    # -- per-delivery metrics -------------------------------------------------
    deliveries: List[Dict[str, Any]] = []
    for d in sorted(delivery_rows, key=lambda x: (x["scope_id"], x["ad_id"], x["delivery_date"])):
        scope = case_scopes.get(d["scope_id"], {})
        ad = ads_info.get(d["ad_id"], {})
        is_peer = ad.get("ad_source") == "peer"

        outcome = latest_outcome.get((d["delivery_id"], success_event), {})
        count = outcome.get("count")
        o_status = _outcome_status(
            count, outcome.get("stage"), outcome.get("settles_on"), cutoff
        )

        report = latest_secondary.get(d["delivery_id"], {})
        sec_rate = _rate(report.get("numerator"), report.get("denominator"))
        s_status = _secondary_status(
            report.get("numerator"),
            report.get("denominator"),
            report.get("settles_on"),
            cutoff,
        )

        primary = _primary_value(objective, d["spend_usd"], count, outcome_value)
        meets = _meets_limit(sec_rate, secondary_operator, secondary_limit)

        limit = ad_limits.get((d["ad_id"], d["scope_id"]), {})
        max_spend = limit.get("max_spend_usd")
        capacity = limit.get("remaining_capacity")
        capacity_usd = (
            _round(capacity * primary) if capacity is not None and primary else None
        )
        scope_cap = scope.get("max_spend_usd")
        cap_candidates = [c for c in (max_spend, capacity_usd, scope_cap) if c is not None]
        allocation_cap = _round(min(cap_candidates)) if cap_candidates else None

        settles_on = report.get("settles_on") or outcome.get("settles_on")
        settles_late = bool(settles_on and decision_deadline and settles_on > decision_deadline)

        deliveries.append({
            "delivery_id": d["delivery_id"],
            "ad_id": d["ad_id"],
            "scope_id": d["scope_id"],
            "ad_source": ad.get("ad_source"),
            "is_peer": is_peer,
            "delivery_date": d["delivery_date"],
            "outcome_report_id": outcome.get("report_id"),
            "secondary_report_id": report.get("report_id"),
            "impressions": d["impressions"],
            "clicks": d["clicks"],
            "ctr_pct": _round(100.0 * d["clicks"] / d["impressions"]) if d["impressions"] else None,
            "spend_usd": _round(d["spend_usd"]),
            "qualifying_outcomes": count,
            "primary_name": objective,
            "primary_value": primary,
            "primary_status": o_status,
            "secondary_name": secondary_metric or None,
            "secondary_value": sec_rate,
            "secondary_status": s_status,
            "secondary_operator": secondary_operator,
            "secondary_limit": secondary_limit,
            "secondary_counts": (
                {"numerator": report.get("numerator"), "denominator": report.get("denominator")}
                if report else None
            ),
            "meets_secondary_limit": meets,
            "settles_on": settles_on,
            "settles_after_decision_deadline": settles_late,
            "scope_max_spend_usd": scope_cap,
            "ad_max_spend_usd": max_spend,
            "ad_remaining_capacity": capacity,
            "capacity_implied_usd": capacity_usd,
            "allocation_cap_usd": allocation_cap,
        })

    # -- pooled metrics per (ad, scope) --------------------------------------
    aggregated: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for d in deliveries:
        key = (d["ad_id"], d["scope_id"])
        agg = aggregated.setdefault(key, {
            "ad_id": d["ad_id"],
            "scope_id": d["scope_id"],
            "ad_source": d["ad_source"],
            "delivery_ids": [],
            "outcome_report_ids": [],
            "secondary_report_ids": [],
            "spend_usd": 0.0,
            "qualifying_outcomes": 0,
            "impressions": 0,
            "clicks": 0,
            "secondary_numerator": 0,
            "secondary_denominator": 0,
            "secondary_seen": False,
            "secondary_pending": False,
            "primary_statuses": set(),
            "secondary_statuses": set(),
            "settles_on": None,
            "settles_after_decision_deadline": False,
            "scope_max_spend_usd": d["scope_max_spend_usd"],
            "ad_max_spend_usd": d["ad_max_spend_usd"],
            "ad_remaining_capacity": d["ad_remaining_capacity"],
            "capacity_implied_usd": d["capacity_implied_usd"],
            "allocation_cap_usd": d["allocation_cap_usd"],
        })
        agg["delivery_ids"].append(d["delivery_id"])
        if d.get("outcome_report_id"):
            agg["outcome_report_ids"].append(d["outcome_report_id"])
        if d.get("secondary_report_id"):
            agg["secondary_report_ids"].append(d["secondary_report_id"])
        agg["spend_usd"] += d["spend_usd"] or 0.0
        agg["qualifying_outcomes"] += d["qualifying_outcomes"] or 0
        agg["impressions"] += d["impressions"] or 0
        agg["clicks"] += d["clicks"] or 0
        agg["primary_statuses"].add(d["primary_status"])
        agg["secondary_statuses"].add(d["secondary_status"])
        counts = d["secondary_counts"] or {}
        if counts.get("denominator") is not None:
            agg["secondary_seen"] = True
            agg["secondary_denominator"] += counts.get("denominator") or 0
            if counts.get("numerator") is not None:
                agg["secondary_numerator"] += counts["numerator"]
            else:
                agg["secondary_pending"] = True
        if d["settles_after_decision_deadline"]:
            agg["settles_after_decision_deadline"] = True
        if d["settles_on"] and not agg["settles_on"]:
            agg["settles_on"] = d["settles_on"]
        for field, source in (
            ("scope_max_spend_usd", "scope_max_spend_usd"),
            ("ad_max_spend_usd", "ad_max_spend_usd"),
            ("ad_remaining_capacity", "ad_remaining_capacity"),
            ("capacity_implied_usd", "capacity_implied_usd"),
            ("allocation_cap_usd", "allocation_cap_usd"),
        ):
            value = d[source]
            if value is not None and agg[field] is None:
                agg[field] = value

    ad_scope_metrics: Dict[str, Dict[str, Any]] = {}
    for (ad_id, scope_id), agg in aggregated.items():
        outcomes = agg["qualifying_outcomes"]
        spend = agg["spend_usd"]
        primary = _primary_value(objective, spend, outcomes, outcome_value)
        if agg["secondary_pending"] or "pending" in agg["secondary_statuses"]:
            sec_status = "pending"
        elif "partial_window" in agg["secondary_statuses"]:
            sec_status = "partial_window"
        elif agg["secondary_seen"]:
            sec_status = "confirmed"
        else:
            sec_status = "unavailable"
        sec_rate = None
        if agg["secondary_seen"] and not agg["secondary_pending"]:
            sec_rate = _rate(agg["secondary_numerator"], agg["secondary_denominator"])
        if agg["secondary_seen"] and agg["secondary_pending"] and agg["secondary_denominator"]:
            # Report the known counts but keep the value null while pending.
            sec_rate = None
        if "confirmed" in agg["primary_statuses"]:
            primary_status = "confirmed"
        elif "partial_window" in agg["primary_statuses"]:
            primary_status = "partial_window"
        elif "pending" in agg["primary_statuses"]:
            primary_status = "pending"
        else:
            primary_status = "unavailable"

        record = {
            "ad_id": ad_id,
            "scope_id": scope_id,
            "ad_source": agg["ad_source"],
            "delivery_ids": agg["delivery_ids"],
            "outcome_report_ids": agg["outcome_report_ids"],
            "secondary_report_ids": agg["secondary_report_ids"],
            "spend_usd": _round(spend),
            "qualifying_outcomes": outcomes,
            "impressions": agg["impressions"],
            "clicks": agg["clicks"],
            "ctr_pct": _round(100.0 * agg["clicks"] / agg["impressions"]) if agg["impressions"] else None,
            "primary_name": objective,
            "primary_value": primary,
            "primary_unit": _primary_unit(objective),
            "primary_status": primary_status,
            "secondary_name": secondary_metric or None,
            "secondary_value": sec_rate,
            "secondary_unit": "percent" if secondary_metric else None,
            "secondary_status": sec_status,
            "secondary_operator": secondary_operator,
            "secondary_limit": secondary_limit,
            "secondary_counts": (
                {
                    "numerator": agg["secondary_numerator"],
                    "denominator": agg["secondary_denominator"],
                    "pending": agg["secondary_pending"],
                }
                if agg["secondary_seen"] else None
            ),
            "meets_secondary_limit": _meets_limit(sec_rate, secondary_operator, secondary_limit),
            "settles_on": agg["settles_on"],
            "settles_after_decision_deadline": agg["settles_after_decision_deadline"],
            "scope_max_spend_usd": agg["scope_max_spend_usd"],
            "ad_max_spend_usd": agg["ad_max_spend_usd"],
            "ad_remaining_capacity": agg["ad_remaining_capacity"],
            "capacity_implied_usd": agg["capacity_implied_usd"],
            "allocation_cap_usd": agg["allocation_cap_usd"],
            "eligible": case_scopes.get(scope_id, {}).get("eligible"),
            "is_peer": agg["ad_source"] == "peer",
        }
        ad_scope_metrics[f"{ad_id}|{scope_id}"] = record

    # -- deterministic allocation envelope -----------------------------------
    candidates = [
        m for m in ad_scope_metrics.values()
        if m["eligible"] == 1
        and not m["is_peer"]
        and m["primary_status"] == "confirmed"
        and m["primary_value"] is not None
        and m["meets_secondary_limit"] is not False
    ]
    if objective == "net_value":
        candidates.sort(key=lambda m: (-(m["primary_value"] or 0), m["ad_id"]))
    elif objective == "max_confirmed_outcomes":
        candidates.sort(key=lambda m: (-(m["primary_value"] or 0), m["ad_id"]))
    else:
        candidates.sort(key=lambda m: (m["primary_value"] or float("inf"), m["ad_id"]))

    reference_allocations: List[Dict[str, Any]] = []
    remaining = budget
    used_scopes: set = set()
    for m in candidates:
        if remaining <= 0:
            break
        if m["scope_id"] in used_scopes:
            continue
        cap = m["allocation_cap_usd"]
        amount = remaining if cap is None else min(cap, remaining)
        amount = _round(amount)
        if not amount or amount <= 0:
            continue
        reference_allocations.append({
            "ad_variant_id": m["ad_id"],
            "scope": {"scope_id": m["scope_id"]},
            "allocation_usd": amount,
            "primary_value": m["primary_value"],
            "secondary_value": m["secondary_value"],
            "secondary_status": m["secondary_status"],
            "cap_usd": cap,
            "delivery_ids": m["delivery_ids"],
        })
        used_scopes.add(m["scope_id"])
        remaining = _round(remaining - amount)

    # -- A/B comparisons ------------------------------------------------------
    conn = _connect("ab_tests.sqlite")
    try:
        ab_rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM ab_tests WHERE reported_on <= ? "
            f"AND delivery_id IN ({marks}) ORDER BY comparison_id, arm_id",
            [cutoff, *delivery_ids],
        )]
    finally:
        conn.close()

    comparisons: Dict[str, Dict[str, Any]] = {}
    for row in ab_rows:
        comp = comparisons.setdefault(row["comparison_id"], {
            "comparison_id": row["comparison_id"],
            "varied": [],
            "held_fixed": [],
            "arms": {},
            "reported_on": row["reported_on"],
        })
        # Keep the concise "what changed" sentence rather than the whole prose.
        changed = row["changed_element"] or ""
        match = re.search(r"[^.]*changed from[^.]*\.", changed)
        changed_text = match.group(0).strip() if match else _clip(changed, 200)
        if changed_text and changed_text not in comp["varied"]:
            comp["varied"].append(changed_text)

        # Turn "Both arms shared copy, CTA label, offer, ..." into a short list.
        fixed = row["held_fixed"] or ""
        shared = re.search(r"shared\s+(.+?)\.", fixed)
        if shared:
            parts = re.split(r",\s*|\s+and\s+", shared.group(1))
            for part in parts:
                part = re.sub(r"^and\s+", "", part.strip())
                if part and part not in comp["held_fixed"]:
                    comp["held_fixed"].append(part)
        elif fixed:
            clipped = _clip(fixed, 200)
            if clipped not in comp["held_fixed"]:
                comp["held_fixed"].append(clipped)

        arm = comp["arms"].setdefault(row["arm_id"], {
            "arm_id": row["arm_id"],
            "delivery_ids": [],
            "assignment_method": _clip(row["assignment_method"], 300),
        })
        arm["delivery_ids"].append(row["delivery_id"])

    for comp in comparisons.values():
        for arm in comp["arms"].values():
            agg_spend = 0.0
            agg_outcomes = 0
            num = 0
            den = 0
            seen = False
            pending = False
            statuses = set()
            for did in arm["delivery_ids"]:
                dm = next((x for x in deliveries if x["delivery_id"] == did), None)
                if not dm:
                    continue
                agg_spend += dm["spend_usd"] or 0.0
                agg_outcomes += dm["qualifying_outcomes"] or 0
                statuses.add(dm["secondary_status"])
                counts = dm["secondary_counts"] or {}
                if counts.get("denominator") is not None:
                    seen = True
                    den += counts["denominator"] or 0
                    if counts.get("numerator") is None:
                        pending = True
                    else:
                        num += counts["numerator"]
            arm["spend_usd"] = _round(agg_spend)
            arm["qualifying_outcomes"] = agg_outcomes
            arm["cost_per_outcome"] = _round(agg_spend / agg_outcomes) if agg_outcomes else None
            arm["secondary_value"] = None if (pending or not seen) else _rate(num, den)
            arm["secondary_status"] = (
                "pending" if pending else ("confirmed" if seen else "unavailable")
            )
            arm["meets_secondary_limit"] = _meets_limit(
                arm["secondary_value"], secondary_operator, secondary_limit
            )
        comp["arms"] = list(comp["arms"].values())

    # -- video segment metrics ------------------------------------------------
    conn = _connect("video_segment_metrics.sqlite")
    try:
        video_rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM video_segment_metrics WHERE reported_on <= ? "
            f"AND delivery_id IN ({marks}) ORDER BY delivery_id, segment_start_ms",
            [cutoff, *delivery_ids],
        )]
    finally:
        conn.close()

    video_segments = []
    for row in video_rows:
        delivery = delivery_by_id.get(row["delivery_id"], {})
        start, end = row["segment_start_ms"], row["segment_end_ms"]
        playbacks = row["playbacks_at_start"] or 0
        video_segments.append({
            "segment_report_id": row["segment_report_id"],
            "delivery_id": row["delivery_id"],
            "ad_id": delivery.get("ad_id"),
            "scope_id": delivery.get("scope_id"),
            "window": _window_label(start, end),
            "start_ms": start,
            "end_ms": end,
            "duration_s": _round((end - start) / 1000.0) if end is not None else None,
            "playbacks_at_start": playbacks,
            "playbacks_at_end": row["playbacks_at_end"],
            "retention_pct": _round(100.0 * (row["playbacks_at_end"] or 0) / playbacks) if playbacks else None,
            "cta_clicks": row["cta_clicks"],
            "reported_on": row["reported_on"],
        })

    # -- peer benchmarks ------------------------------------------------------
    # Deliberately compact: the raw delivery fields are already pooled in
    # ad_scope_metrics, while ad copy / CTA / brand are needed for creative
    # inspiration and every delivery id is kept for citations.
    peer_benchmarks = []
    for m in sorted(
        (x for x in ad_scope_metrics.values() if x["is_peer"]),
        key=lambda x: (x["scope_id"], x["ad_id"]),
    ):
        ad = ads_info.get(m["ad_id"], {})
        peer_benchmarks.append({
            "ad_id": m["ad_id"],
            "scope_id": m["scope_id"],
            "ad_source": m["ad_source"],
            "brand": ad.get("brand"),
            "ad_copy": _clip(ad.get("ad_copy"), 300),
            "cta": ad.get("cta"),
            "delivery_ids": m["delivery_ids"],
            "outcome_report_ids": m["outcome_report_ids"],
            "secondary_report_ids": m["secondary_report_ids"],
            "spend_usd": m["spend_usd"],
            "qualifying_outcomes": m["qualifying_outcomes"],
            "primary_name": m["primary_name"],
            "primary_value": m["primary_value"],
            "primary_status": m["primary_status"],
            "secondary_value": m["secondary_value"],
            "secondary_status": m["secondary_status"],
            "secondary_operator": m["secondary_operator"],
            "secondary_limit": m["secondary_limit"],
            "meets_secondary_limit": m["meets_secondary_limit"],
        })

    # Compact delivery index: keep every delivery/report id, drop raw metrics
    # that are already pooled in ad_scope_metrics.
    deliveries_public = [
        {
            "delivery_id": d["delivery_id"],
            "ad_id": d["ad_id"],
            "scope_id": d["scope_id"],
            "ad_source": d["ad_source"],
            "is_peer": d["is_peer"],
            "delivery_date": d["delivery_date"],
            "outcome_report_id": d.get("outcome_report_id"),
            "secondary_report_id": d.get("secondary_report_id"),
        }
        for d in deliveries
    ]

    # -- brief ----------------------------------------------------------------
    brief = {
        "case_id": case_id,
        "campaign_id": campaign_id,
        "question": request.get("question", ""),
        "as_of": cutoff,
        "decision_deadline": decision_deadline,
        "budget_usd": _round(budget),
        "objective": objective,
        "success_event": success_event,
        "outcome_value_usd": outcome_value,
        "incentive_cost_usd": request.get("incentive_cost_usd") or None,
        "secondary_metric": secondary_metric,
        "secondary_operator": secondary_operator,
        "secondary_limit_pct": secondary_limit,
    }

    # Client scopes plus any peer scope that carried a peer ad of this campaign.
    peer_scope_ids = sorted({d["scope_id"] for d in deliveries if d["scope_id"] not in case_scopes})
    scope_rows_by_id = {s["scope_id"]: s for s in case_scopes.values()}
    if peer_scope_ids:
        conn = _connect("case_scopes.sqlite")
        try:
            peer_marks = ",".join("?" * len(peer_scope_ids))
            for row in conn.execute(
                f"SELECT * FROM case_scopes WHERE scope_id IN ({peer_marks})",
                peer_scope_ids,
            ):
                scope_rows_by_id[row["scope_id"]] = dict(row)
        finally:
            conn.close()

    scope_public = [
        {
            "scope_id": s["scope_id"],
            "eligible": s.get("eligible"),
            "peer_scope": s.get("case_id") is None,
            "max_spend_usd": s.get("max_spend_usd"),
            "country": s.get("country"),
            "region": s.get("region"),
            "audience": s.get("audience"),
            "platform": s.get("platform"),
            "channel": s.get("channel"),
            "device": s.get("device"),
            "os": s.get("os"),
            "language": s.get("language"),
            "age_band": s.get("age_band"),
        }
        for s in scope_rows_by_id.values()
    ]

    # Eligible scopes with no in-cutoff deliveries still need to be visible.
    delivered_scope_ids = {d["scope_id"] for d in deliveries}
    for scope in eligible_scopes.values():
        if scope["scope_id"] not in delivered_scope_ids:
            scope["_note"] = "no deliveries on or before as_of"

    # Eligible, non-peer pairs with delivery evidence: every one of these must
    # appear in decision_metrics so losing placements are visible too.
    reference_decision_metrics = [
        decision_metric_entry(m)
        for m in sorted(
            ad_scope_metrics.values(), key=lambda m: (m["scope_id"], m["ad_id"])
        )
        if m["eligible"] == 1 and not m["is_peer"]
    ]

    return {
        "case_id": case_id,
        "brief": brief,
        "campaign_brief_markdown": campaign_brief_text(campaign_id),
        "campaign": {"campaign_id": campaign_id, "ads": len(ad_rows), "peer_ads": len(peer_ad_ids)},
        "scopes": scope_public,
        "eligible_scope_ids": sorted(eligible_scopes),
        "ineligible_scope_ids": sorted(ineligible_scopes),
        "deliveries": deliveries_public,
        "ad_scope_metrics": ad_scope_metrics,
        "reference_decision_metrics": reference_decision_metrics,
        "reference_allocation_envelope": {
            "note": (
                "Deterministic starting point built only from confirmed primary "
                "results, secondary-limit passes and recorded spend/capacity caps. "
                "The agent may adjust it, but the final plan must keep budget math, "
                "eligibility and caps valid."
            ),
            "allocations": reference_allocations,
            "allocated_usd": _round(sum(a["allocation_usd"] for a in reference_allocations)),
            "unallocated_budget_usd": _round(
                budget - sum(a["allocation_usd"] for a in reference_allocations)
            ),
        },
        "ad_limits": public_ad_limits,
        "ab_tests": list(comparisons.values()),
        "video_segments": video_segments,
        "peer_benchmarks": peer_benchmarks,
        "cap_summary": {
            "budget_usd": _round(budget),
            "eligible_scope_cap_total_usd": _round(
                sum(s.get("max_spend_usd") or 0 for s in eligible_scopes.values())
            ),
        },
    }


async def get_case_dossier(case_id: str) -> Dict[str, Any]:
    """Tool: full cutoff-aware evidence dossier for one case."""
    return build_dossier(case_id)


# ---------------------------------------------------------------------------
# inspect_creatives
# ---------------------------------------------------------------------------

def _cutoff_for_ads(ad_ids: List[str]) -> Optional[str]:
    """Earliest case cutoff for the campaigns these ads belong to."""
    requests = load_requests()
    campaigns = set()
    conn = _connect("ads.sqlite")
    try:
        for ad_id in ad_ids:
            row = conn.execute(
                "SELECT campaign_id FROM ads WHERE ad_id = ?", (ad_id,)
            ).fetchone()
            if row and row["campaign_id"]:
                campaigns.add(row["campaign_id"])
    finally:
        conn.close()
    cutoffs = [
        _parse_date(r.get("as_of"))
        for r in requests.values()
        if r.get("campaign_id") in campaigns and r.get("as_of")
    ]
    cutoffs = [c for c in cutoffs if c]
    return min(cutoffs) if cutoffs else None


def inspect_creatives(ad_ids: List[str], as_of: Optional[str] = None) -> Dict[str, Any]:
    """Tool: cached multimodal analysis, copy and video segments for ads.

    Video engagement is restricted to rows dated on or before ``as_of``. When
    the caller omits it, the earliest cutoff of the matching campaigns' cases
    is used so future reports never leak into the evidence.
    """
    if isinstance(ad_ids, str):
        ad_ids = [part.strip() for part in ad_ids.replace(";", ",").split(",") if part.strip()]
    ad_ids = [str(ad_id) for ad_id in (ad_ids or [])]
    cutoff = _parse_date(as_of) or _cutoff_for_ads(ad_ids)
    index = load_creative_index()
    results: Dict[str, Any] = {}

    conn = _connect("ads.sqlite")
    try:
        for ad_id in ad_ids:
            ad = conn.execute("SELECT * FROM ads WHERE ad_id = ?", (ad_id,)).fetchone()
            ad = dict(ad) if ad else {}
            analysis = get_analysis_for_ad(ad_id, index) or {}
            entry = {
                "ad_id": ad_id,
                "campaign_id": ad.get("campaign_id"),
                "brand": ad.get("brand"),
                "ad_source": ad.get("ad_source"),
                "media_path": get_media_path_for_ad(ad_id),
                "ad_copy": ad.get("ad_copy"),
                "cta": ad.get("cta"),
                "indexed": bool(analysis) and "_error" not in analysis,
                "headline": analysis.get("headline"),
                "on_screen_text": analysis.get("on_screen_text"),
                "spoken_audio": analysis.get("spoken_audio"),
                "visual_scenes": analysis.get("visual_scenes", []),
                "offers_claims": analysis.get("offers_claims"),
                "language": analysis.get("language"),
                "creative_cta": analysis.get("cta"),
            }
            if analysis.get("_error"):
                entry["index_error"] = analysis["_error"]
            results[ad_id] = entry
    finally:
        conn.close()

    # Attach timestamped video engagement for those ads, cutoff-aware.
    conn_delivery = _connect("delivery_report.sqlite")
    conn = _connect("video_segment_metrics.sqlite")
    try:
        for ad_id in ad_ids:
            if cutoff:
                delivery_rows = conn_delivery.execute(
                    "SELECT delivery_id FROM delivery_report "
                    "WHERE ad_id = ? AND delivery_date <= ?",
                    (ad_id, cutoff),
                ).fetchall()
            else:
                delivery_rows = conn_delivery.execute(
                    "SELECT delivery_id FROM delivery_report WHERE ad_id = ?", (ad_id,)
                ).fetchall()
            delivery_ids = [r["delivery_id"] for r in delivery_rows]
            if not delivery_ids:
                continue
            marks = ",".join("?" * len(delivery_ids))
            if cutoff:
                rows = conn.execute(
                    f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({marks}) "
                    "AND reported_on <= ? ORDER BY delivery_id, segment_start_ms",
                    [*delivery_ids, cutoff],
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({marks}) "
                    "ORDER BY delivery_id, segment_start_ms",
                    delivery_ids,
                ).fetchall()
            segments = []
            for row in rows:
                segments.append({
                    "segment_report_id": row["segment_report_id"],
                    "delivery_id": row["delivery_id"],
                    "window": _window_label(row["segment_start_ms"], row["segment_end_ms"]),
                    "playbacks_at_start": row["playbacks_at_start"],
                    "playbacks_at_end": row["playbacks_at_end"],
                    "retention_pct": _round(
                        100.0 * (row["playbacks_at_end"] or 0) / row["playbacks_at_start"]
                    ) if row["playbacks_at_start"] else None,
                    "cta_clicks": row["cta_clicks"],
                    "reported_on": row["reported_on"],
                })
            if segments:
                results[ad_id]["video_segments"] = segments
    finally:
        conn.close()
        conn_delivery.close()

    return results


# ---------------------------------------------------------------------------
# verify_plan
# ---------------------------------------------------------------------------

def _plan_arrays(plan: Dict[str, Any]) -> Dict[str, List[Any]]:
    return {
        "allocations": plan.get("allocations") or [],
        "decision_metrics": plan.get("decision_metrics") or [],
        "creative_recommendations": plan.get("creative_recommendations") or [],
        "comparisons": plan.get("comparisons") or [],
        "evidence_refs": plan.get("evidence_refs") or [],
    }


def _check_metric_values(
    idx: int,
    entry: Dict[str, Any],
    metric: Dict[str, Any],
    errors: List[str],
) -> None:
    """Compare a reported decision metric with the dossier's precomputed record."""
    primary = entry.get("primary") or {}
    secondary = entry.get("secondary") or {}

    def _nums_match(reported: Any, expected: Any) -> bool:
        if reported is None and expected is None:
            return True
        if reported is None or expected is None:
            return False
        try:
            return abs(float(reported) - float(expected)) <= 0.011
        except (TypeError, ValueError):
            return False

    if primary.get("status") != metric["primary_status"]:
        errors.append(
            f"decision_metrics[{idx}].primary status {primary.get('status')!r} "
            f"does not match dossier {metric['primary_status']!r}"
        )
    if not _nums_match(primary.get("value"), metric["primary_value"]):
        errors.append(
            f"decision_metrics[{idx}].primary value {primary.get('value')!r} "
            f"does not match dossier {metric['primary_value']!r}"
        )
    if primary.get("unit") != metric.get("primary_unit"):
        errors.append(
            f"decision_metrics[{idx}].primary unit {primary.get('unit')!r} is not "
            f"{metric.get('primary_unit')!r}"
        )
    if secondary.get("status") != metric["secondary_status"]:
        errors.append(
            f"decision_metrics[{idx}].secondary status {secondary.get('status')!r} "
            f"does not match dossier {metric['secondary_status']!r}"
        )
    if not _nums_match(secondary.get("value"), metric["secondary_value"]):
        errors.append(
            f"decision_metrics[{idx}].secondary value {secondary.get('value')!r} "
            f"does not match dossier {metric['secondary_value']!r}"
        )
    if not _nums_match(secondary.get("limit"), metric["secondary_limit"]):
        errors.append(
            f"decision_metrics[{idx}].secondary limit {secondary.get('limit')!r} "
            f"does not match dossier {metric['secondary_limit']!r}"
        )
    if secondary.get("operator", "<=") != metric["secondary_operator"]:
        errors.append(
            f"decision_metrics[{idx}].secondary operator {secondary.get('operator')!r} "
            f"does not match dossier {metric['secondary_operator']!r}"
        )
    reported_meets = secondary.get("meets_limit")
    expected_meets = metric["meets_secondary_limit"]
    if expected_meets is None:
        if reported_meets is not None:
            errors.append(
                f"decision_metrics[{idx}].secondary meets_limit must be null "
                "when the dossier cannot establish a pass or fail"
            )
    elif reported_meets is None or bool(reported_meets) != bool(expected_meets):
        errors.append(
            f"decision_metrics[{idx}].secondary meets_limit "
            f"{reported_meets!r} does not match dossier {expected_meets!r}"
        )


def verify_plan(case_id: str, plan_json: str) -> Dict[str, Any]:
    """Tool: deterministic checks for a proposed plan."""
    errors: List[str] = []
    warnings: List[str] = []

    try:
        plan = json.loads(plan_json) if isinstance(plan_json, str) else plan_json
    except json.JSONDecodeError as exc:
        return {"pass": False, "errors": [f"Plan is not valid JSON: {exc}"], "warnings": []}
    if not isinstance(plan, dict):
        return {"pass": False, "errors": ["Plan must be a JSON object"], "warnings": []}

    dossier = build_dossier(case_id)
    if dossier.get("error"):
        return {"pass": False, "errors": [dossier["error"]], "warnings": []}

    budget = float(dossier["brief"]["budget_usd"] or 0)
    eligible = set(dossier["eligible_scope_ids"])
    ineligible = set(dossier["ineligible_scope_ids"])
    metrics = dossier["ad_scope_metrics"]

    required_arrays = [
        "allocations", "decision_metrics", "creative_recommendations",
        "comparisons", "evidence_refs",
    ]
    for key in required_arrays:
        if key not in plan:
            errors.append(f"Missing required field '{key}'")
        elif not isinstance(plan.get(key), list):
            errors.append(f"Field '{key}' must be an array")
    if not isinstance(plan.get("rationale"), str) or not plan.get("rationale", "").strip():
        errors.append("Field 'rationale' must be a non-empty string")
    if plan.get("unallocated_budget_usd") is None:
        errors.append("Missing required field 'unallocated_budget_usd'")

    arrays = _plan_arrays(plan)
    allocations = arrays["allocations"]

    # -- allocations ----------------------------------------------------------
    seen_pairs = set()
    allocated_sum = 0.0
    for idx, alloc in enumerate(allocations):
        if not isinstance(alloc, dict):
            errors.append(f"allocations[{idx}] must be an object")
            continue
        ad_id = alloc.get("ad_variant_id")
        scope = alloc.get("scope") or {}
        scope_id = scope.get("scope_id") if isinstance(scope, dict) else None
        amount = alloc.get("allocation_usd")
        if not ad_id or not scope_id:
            errors.append(f"allocations[{idx}] needs ad_variant_id and scope.scope_id")
            continue
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            errors.append(f"allocations[{idx}] allocation_usd must be numeric")
            continue
        if amount <= 0:
            errors.append(f"allocations[{idx}] allocation_usd must be positive")
        if scope_id in ineligible:
            errors.append(f"allocations[{idx}] uses ineligible scope {scope_id}")
        elif scope_id not in eligible:
            errors.append(f"allocations[{idx}] scope {scope_id} does not belong to {case_id}")
        pair = (ad_id, scope_id)
        if pair in seen_pairs:
            errors.append(f"allocations[{idx}] duplicates {ad_id}/{scope_id}")
        seen_pairs.add(pair)

        metric = metrics.get(f"{ad_id}|{scope_id}")
        if metric is None:
            errors.append(f"allocations[{idx}] {ad_id}/{scope_id} has no delivery evidence")
        else:
            if metric.get("is_peer"):
                errors.append(f"allocations[{idx}] {ad_id} is a peer ad and cannot be funded")
            cap = metric.get("allocation_cap_usd")
            if cap is not None and amount > cap + 0.01:
                errors.append(
                    f"allocations[{idx}] {ad_id}/{scope_id} ${amount:.2f} exceeds cap ${cap:.2f}"
                )
            if metric.get("meets_secondary_limit") is False:
                errors.append(
                    f"allocations[{idx}] {ad_id}/{scope_id} fails the secondary limit "
                    f"({metric.get('secondary_value')} {metric.get('secondary_operator')} "
                    f"{metric.get('secondary_limit')})"
                )
        allocated_sum += amount

    allocated_sum = _round(allocated_sum) or 0.0
    if allocated_sum > budget + 0.01:
        errors.append(f"Allocated ${allocated_sum:.2f} exceeds budget ${budget:.2f}")

    try:
        unallocated = float(plan.get("unallocated_budget_usd"))
        expected = _round(budget - allocated_sum)
        if abs(unallocated - expected) > 0.01:
            errors.append(
                f"unallocated_budget_usd {unallocated:.2f} does not equal "
                f"budget - allocations = {expected:.2f}"
            )
        if unallocated < -0.01:
            errors.append("unallocated_budget_usd cannot be negative")
    except (TypeError, ValueError):
        errors.append("unallocated_budget_usd must be numeric")

    # -- decision metrics -----------------------------------------------------
    covered = set()
    for idx, entry in enumerate(arrays["decision_metrics"]):
        if not isinstance(entry, dict):
            errors.append(f"decision_metrics[{idx}] must be an object")
            continue
        for key in ("ad_variant_id", "scope", "primary", "secondary"):
            if key not in entry:
                errors.append(f"decision_metrics[{idx}] missing '{key}'")
        scope = entry.get("scope") or {}
        scope_id = scope.get("scope_id") if isinstance(scope, dict) else None
        ad_id = entry.get("ad_variant_id")
        if ad_id and scope_id:
            covered.add((ad_id, scope_id))
            metric = metrics.get(f"{ad_id}|{scope_id}")
            if metric is None:
                errors.append(f"decision_metrics[{idx}] {ad_id}/{scope_id} has no delivery evidence")
            else:
                _check_metric_values(idx, entry, metric, errors)
        primary = entry.get("primary") or {}
        secondary = entry.get("secondary") or {}
        for key in ("name", "value", "unit", "status"):
            if key not in primary:
                errors.append(f"decision_metrics[{idx}].primary missing '{key}'")
        for key in ("name", "value", "unit", "status", "operator", "limit", "meets_limit"):
            if key not in secondary:
                errors.append(f"decision_metrics[{idx}].secondary missing '{key}'")
        value = secondary.get("value")
        limit = secondary.get("limit")
        operator = secondary.get("operator", "<=")
        meets = secondary.get("meets_limit")
        if value is not None and limit is not None and meets is not None:
            expected_meets = value >= limit if operator == ">=" else value <= limit
            if bool(meets) != bool(expected_meets):
                errors.append(
                    f"decision_metrics[{idx}].secondary meets_limit={meets} contradicts "
                    f"{value} {operator} {limit}"
                )
        if primary.get("status") not in {
            "confirmed", "pending", "unavailable", "partial_window", "projected"
        }:
            errors.append(f"decision_metrics[{idx}].primary has invalid status")
        if secondary.get("status") not in {
            "confirmed", "pending", "unavailable", "partial_window", "projected"
        }:
            errors.append(f"decision_metrics[{idx}].secondary has invalid status")

    for pair in seen_pairs:
        if pair not in covered:
            errors.append(
                f"allocated pair {pair[0]}/{pair[1]} has no decision_metrics entry"
            )

    # Every eligible campaign ad/scope pair with evidence must be reported so
    # losing and pending placements are visible, not just the funded ones.
    eligible_pairs = {
        (m["ad_id"], m["scope_id"])
        for m in metrics.values()
        if m.get("eligible") == 1 and not m.get("is_peer")
    }
    for ad_id, scope_id in sorted(eligible_pairs - covered):
        errors.append(
            f"decision_metrics is missing eligible pair {ad_id}/{scope_id} "
            "(report every eligible campaign pair, not only funded ones)"
        )

    # -- creative recommendations --------------------------------------------
    for idx, entry in enumerate(arrays["creative_recommendations"]):
        if not isinstance(entry, dict):
            errors.append(f"creative_recommendations[{idx}] must be an object")
            continue
        for key in ("element", "proposed_change"):
            if not entry.get(key):
                errors.append(f"creative_recommendations[{idx}] missing '{key}'")
        if "ad_variant_id" not in entry:
            errors.append(f"creative_recommendations[{idx}] missing 'ad_variant_id'")

    # -- comparisons ----------------------------------------------------------
    for idx, entry in enumerate(arrays["comparisons"]):
        if not isinstance(entry, dict):
            errors.append(f"comparisons[{idx}] must be an object")
            continue
        for key in ("status", "comparison_id", "arms", "varied", "held_fixed"):
            if key not in entry:
                errors.append(f"comparisons[{idx}] missing '{key}'")
        status = entry.get("status")
        if status not in ("analyzed", "proposed"):
            errors.append(f"comparisons[{idx}] status must be 'analyzed' or 'proposed'")
        for key in ("arms", "varied", "held_fixed"):
            if not isinstance(entry.get(key), list):
                errors.append(f"comparisons[{idx}].{key} must be a list")
        if status == "analyzed":
            if not entry.get("comparison_id"):
                errors.append(f"comparisons[{idx}] analyzed entry needs a comparison_id")
            if not entry.get("finding"):
                errors.append(f"comparisons[{idx}] analyzed entry needs a finding")
        if status == "proposed" and not entry.get("decision_rule"):
            errors.append(f"comparisons[{idx}] proposed entry needs a decision_rule")

    # -- evidence -------------------------------------------------------------
    for idx, entry in enumerate(arrays["evidence_refs"]):
        if not isinstance(entry, dict):
            errors.append(f"evidence_refs[{idx}] must be an object")
            continue
        for key in ("source_id", "detail"):
            if not entry.get(key):
                errors.append(f"evidence_refs[{idx}] missing '{key}'")

    return {"pass": not errors, "errors": errors, "warnings": warnings}


# ---------------------------------------------------------------------------
# Tool declarations for Gemini function calling
# ---------------------------------------------------------------------------

TOOL_DECLARATIONS: List[Dict[str, Any]] = [
    {
        "name": "get_case_dossier",
        "description": (
            "Retrieve the cutoff-aware evidence dossier for one case: request "
            "brief, campaign Markdown brief, case scopes, deliveries, precomputed "
            "primary and secondary metrics with statuses and limits, ad spend / "
            "capacity caps, pooled A/B comparisons, timestamped video segments, "
            "peer benchmarks, and a deterministic reference allocation envelope."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "case_id": {"type": "string", "description": "Case id, e.g. case_01"},
            },
            "required": ["case_id"],
        },
    },
    {
        "name": "inspect_creatives",
        "description": (
            "Inspect cached multimodal creative analyses for ad ids: headline, "
            "on-screen text, spoken audio, visual scenes with MM:SS timestamps, "
            "offer claims, ad copy, CTA and video segment engagement windows."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ad_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ad ids to inspect, e.g. ['ad_13']",
                },
                "as_of": {
                    "type": "string",
                    "description": (
                        "Case cutoff (YYYY-MM-DD). Video engagement after this "
                        "date is excluded. Omit to use the campaign's case cutoff."
                    ),
                },
            },
            "required": ["ad_ids"],
        },
    },
    {
        "name": "verify_plan",
        "description": (
            "Validate a proposed plan JSON string against budget math, scope "
            "eligibility, ad spend/capacity caps, the secondary metric limit and "
            "the required output schema. Returns pass, errors and warnings."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "case_id": {"type": "string"},
                "plan_json": {
                    "type": "string",
                    "description": "The full plan serialized as a JSON string",
                },
            },
            "required": ["case_id", "plan_json"],
        },
    },
]

TOOL_REGISTRY = {
    "get_case_dossier": get_case_dossier,
    "inspect_creatives": inspect_creatives,
    "verify_plan": verify_plan,
}


def list_tools() -> List[str]:
    return list(TOOL_REGISTRY.keys())
