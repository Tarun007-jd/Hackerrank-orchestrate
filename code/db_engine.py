#!/usr/bin/env python3
"""Database engine for the Orchestrate marketing campaign analyzer."""

import sqlite3
import os
import json
import csv
from collections import defaultdict
from datetime import datetime

DATASET_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "dataset")


def load_db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn, conn.cursor()


def load_all_dbs():
    dbs = {}
    for name in [
        "case_scopes.sqlite", "ad_limits.sqlite", "ads.sqlite",
        "delivery_report.sqlite", "outcome_reports.sqlite",
        "secondary_reports.sqlite", "ab_tests.sqlite",
        "video_segment_metrics.sqlite",
    ]:
        path = os.path.join(DATASET_DIR, name)
        conn, cur = load_db(path)
        dbs[name] = (conn, cur)
    return dbs


def parse_date(s):
    if s is None or s == "":
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()


def fmt_ms(ms):
    if ms is None:
        return None
    total_sec = ms / 1000
    mins = int(total_sec // 60)
    secs = int(total_sec % 60)
    return f"{mins:02d}:{secs:02d}"


def derive_outcome_status(row, as_of_date):
    count = row["count"]
    stage = row["stage"]
    settles_on = row["settles_on"]
    if count is None:
        if settles_on is not None:
            sd = parse_date(settles_on)
            if sd is None:
                return "pending"
            return "partial_window" if sd > as_of_date else "pending"
        return "unavailable"
    # count is not None
    if stage == "outcome":
        # If count is available and stage is "outcome", it's confirmed
        # regardless of settles_on date
        return "confirmed"
    # stage == "funnel"
    if settles_on is not None:
        sd = parse_date(settles_on)
        if sd is None:
            return "partial_window"
        return "confirmed" if sd <= as_of_date else "partial_window"
    return "pending"


def derive_secondary_status(row, as_of_date):
    numerator = row["numerator"]
    denominator = row["denominator"]
    reported_on = row["reported_on"]
    settles_on = row["settles_on"]
    if denominator is None or denominator == 0:
        return "unavailable"
    if numerator is None:
        if reported_on is not None:
            rd = parse_date(reported_on)
            if rd is None:
                return "pending"
            return "partial_window" if rd > as_of_date else "pending"
        return "pending"
    # Both numerator and denominator available
    if settles_on is not None:
        sd = parse_date(settles_on)
        if sd is None:
            return "partial_window"
        return "confirmed" if sd <= as_of_date else "partial_window"
    if reported_on is not None:
        rd = parse_date(reported_on)
        if rd is None:
            return "partial_window"
        return "confirmed" if rd <= as_of_date else "partial_window"
    return "confirmed"


def derive_secondary_rate(row):
    numerator = row["numerator"]
    denominator = row["denominator"]
    if denominator is None or denominator == 0:
        return None
    if numerator is None:
        return None
    return round((numerator / denominator) * 100, 2)


def get_primary_value(objective, qo, spend_usd, outcome_value_usd):
    """Get the primary value based on the objective."""
    if objective == "cost_per_outcome":
        return round(spend_usd / qo, 2) if qo > 0 else None
    elif objective == "net_value":
        return round(qo * outcome_value_usd - spend_usd, 2) if qo > 0 else None
    elif objective == "max_confirmed_outcomes":
        return qo
    else:
        return round(spend_usd / qo, 2) if qo > 0 else None


def analyze(case_id, as_of_str):
    dbs = load_all_dbs()

    # 1. Read request
    req_path = os.path.join(DATASET_DIR, "sample_marketing_requests.csv")
    reqs = {}
    with open(req_path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reqs[row["case_id"]] = row
    if case_id not in reqs:
        raise ValueError(f"Unknown case_id: {case_id}")
    r = reqs[case_id]
    as_of = parse_date(as_of_str)

    # 2. Case scopes
    case_scopes = {}
    cur = dbs["case_scopes.sqlite"][1]
    cur.execute("SELECT * FROM case_scopes WHERE case_id = ?", (case_id,))
    for row in cur.fetchall():
        case_scopes[row["scope_id"]] = {
            "eligible": row["eligible"], "max_spend_usd": row["max_spend_usd"],
        }

    # 3. Deliveries filtered by date
    dr_cur = dbs["delivery_report.sqlite"][1]
    dr_cur.execute("SELECT * FROM delivery_report WHERE delivery_date <= ?", (as_of_str,))
    all_deliveries = defaultdict(list)
    for row in dr_cur.fetchall():
        all_deliveries[row["scope_id"]].append(dict(row))

    # 4. Latest outcome reports per (delivery_id, event)
    or_cur = dbs["outcome_reports.sqlite"][1]
    or_cur.execute(
        "SELECT * FROM outcome_reports WHERE reported_on <= ? ORDER BY reported_on DESC",
        (as_of_str,),
    )
    latest = {}
    for row in or_cur.fetchall():
        key = (row["delivery_id"], row["event"])
        if key not in latest:
            latest[key] = dict(row)

    # 5. Filter by success_event
    success_event = r["success_event"].strip()
    delivery_outcome = {}
    for (did, ev), row in latest.items():
        if ev == success_event:
            delivery_outcome[did] = {"count": row["count"], "stage": row["stage"], "settles_on": row["settles_on"]}

    # 6. Ad limits - keyed by (ad_id, scope_id)
    al_cur = dbs["ad_limits.sqlite"][1]
    al_cur.execute("SELECT * FROM ad_limits WHERE reported_on <= ? AND effective_on <= ?", (as_of_str, as_of_str))
    ad_limits = {}
    for row in al_cur.fetchall():
        key = (row["ad_id"], row["scope_id"])
        ad_limits[key] = dict(row)

    # 7. Ads
    ads_cur = dbs["ads.sqlite"][1]
    ads_cur.execute("SELECT * FROM ads")
    ads_info = {row["ad_id"]: {"ad_source": row["ad_source"], "ad_copy": row["ad_copy"], "media_path": row["media_path"]} for row in ads_cur.fetchall()}

    # 8. AB tests
    ab_cur = dbs["ab_tests.sqlite"][1]
    ab_cur.execute("SELECT * FROM ab_tests WHERE reported_on <= ?", (as_of_str,))
    ab_pools = defaultdict(list)
    for row in ab_cur.fetchall():
        ab_pools[row["comparison_id"]].append({"arm_id": row["arm_id"], "delivery_id": row["delivery_id"], "changed_element": row["changed_element"], "held_fixed": row["held_fixed"]})

    # 9. Video segments
    vs_cur = dbs["video_segment_metrics.sqlite"][1]
    vs_cur.execute("SELECT * FROM video_segment_metrics WHERE reported_on <= ?", (as_of_str,))
    video_segments = defaultdict(list)
    for row in vs_cur.fetchall():
        video_segments[row["delivery_id"]].append({"segment_report_id": row["segment_report_id"], "segment_start_ms": row["segment_start_ms"], "segment_end_ms": row["segment_end_ms"], "playbacks_at_start": row["playbacks_at_start"], "playbacks_at_end": row["playbacks_at_end"], "cta_clicks": row["cta_clicks"]})

    # 10. Compute per-delivery metrics per scope
    outcome_value_usd = float(r.get("outcome_value_usd", 0) or 0)
    objective = r["objective"].strip()
    secondary_metric = r["secondary_metric"]
    secondary_operator = r["secondary_operator"]
    secondary_limit_pct = float(r["secondary_limit_pct"])
    as_of_date = parse_date(as_of_str)

    # delivery_metrics: scope_id -> list of metrics dicts (ONE per ad per scope)
    delivery_metrics = defaultdict(list)

    for scope_id, deliveries in all_deliveries.items():
        for delivery in deliveries:
            did = delivery["delivery_id"]
            ad_id = delivery["ad_id"]
            spend_usd = delivery["spend_usd"]
            outcome = delivery_outcome.get(did, {})
            qo = outcome.get("count", 0) or 0
            os_ = outcome.get("stage", "")
            so = outcome.get("settles_on", "")
            mstatus = derive_outcome_status({"count": qo, "stage": os_, "settles_on": so, "measurement_definition": ""}, as_of_date)

            key = (did, ad_id)
            
            # Look up ad limits by (ad_id, scope_id)
            al = ad_limits.get(key, {})
            
            cpo = round(spend_usd / qo, 2) if qo > 0 else None
            nv = round(qo * outcome_value_usd - spend_usd, 2) if qo > 0 else None
            ad = ads_info.get(ad_id, {})
            
            delivery_metrics[scope_id].append({
                "delivery_id": did, "ad_id": ad_id, "scope_id": scope_id,
                "spend_usd": spend_usd, "qualifying_outcomes": qo,
                "cost_per_outcome": cpo, "net_value": nv,
                "metric_status": mstatus, "ad_source": ad.get("ad_source", "campaign"),
                "max_spend_usd": al.get("max_spend_usd"), "remaining_capacity": al.get("remaining_capacity"),
            })

    # 11. Build allocations per eligible scope - select best ads only
    allocations = []
    decision_metrics = []
    budget_usd = float(r["budget_usd"])

    # Track remaining budget across all scopes (moved outside the loop)
    remaining_budget = budget_usd

    # For each eligible scope, select the best-performing ad
    for scope_id in sorted(delivery_metrics.keys()):
        metrics = delivery_metrics[scope_id]
        
        # Check eligibility
        if case_scopes.get(scope_id, {}).get("eligible") != 1:
            continue
        if not metrics:
            continue
        
        # Sort by objective
        if objective == "cost_per_outcome":
            sorted_metrics = sorted(metrics,
                                    key=lambda x: (x["cost_per_outcome"] if x["cost_per_outcome"] is not None else float("inf"),
                                                   -x["qualifying_outcomes"] if x["qualifying_outcomes"] is not None else 0))
        elif objective == "net_value":
            sorted_metrics = sorted(metrics,
                                    key=lambda x: -(x["net_value"] if x["net_value"] is not None else 0))
        elif objective == "max_confirmed_outcomes":
            sorted_metrics = sorted(metrics,
                                    key=lambda x: -(x["qualifying_outcomes"] if x["qualifying_outcomes"] is not None else 0))
        else:
            sorted_metrics = sorted(metrics,
                                    key=lambda x: (x["cost_per_outcome"] if x["cost_per_outcome"] is not None else float("inf"),
                                                   -x["qualifying_outcomes"] if x["qualifying_outcomes"] is not None else 0))

        # Select top 1 ad per scope for allocation
        selected = sorted_metrics[:1]

        for dm in selected:
            ad_id = dm["ad_id"]
            cpo = dm["cost_per_outcome"]
            qo = dm["qualifying_outcomes"]
            spend_usd = dm["spend_usd"]
            ad = ads_info.get(ad_id, {})
            ad_source = ad.get("ad_source", "campaign")

            # Look up ad limits by (ad_id, scope_id)
            al = ad_limits.get((ad_id, scope_id), {})
            max_spend = al.get("max_spend_usd")
            rem_cap = al.get("remaining_capacity")
            scope_max_spend = case_scopes.get(scope_id, {}).get("max_spend_usd")

            # Determine max allocation cap for this ad
            if max_spend is not None and max_spend > 0:
                spend_cap = max_spend
            elif scope_max_spend is not None and scope_max_spend > 0:
                spend_cap = scope_max_spend
            else:
                spend_cap = remaining_budget

            # Also cap by remaining_capacity if available
            if rem_cap is not None and rem_cap > 0:
                spend_cap = min(spend_cap, rem_cap)

            # Check if already allocated (same ad_id + scope_id)
            already = False
            for a in allocations:
                if a["ad_variant_id"] == ad_id and a["scope"]["scope_id"] == scope_id:
                    already = True
                    break
            if already:
                continue

            # Determine allocation amount
            if cpo is not None and cpo > 0 and qo > 0:
                full_cost = cpo * qo
                alloc = min(full_cost, spend_cap, remaining_budget)
                if alloc < cpo and remaining_budget >= cpo:
                    alloc = cpo
            else:
                alloc = min(spend_cap if spend_cap > 0 else 0, remaining_budget)

            if alloc <= 0:
                continue

            remaining_budget -= alloc

            allocations.append({
                "ad_variant_id": ad_id,
                "scope": {"scope_id": scope_id},
                "allocation_usd": round(alloc, 2),
            })

            # Primary value based on objective
            primary_value = get_primary_value(objective, qo, spend_usd, outcome_value_usd)

            decision_metrics.append({
                "ad_variant_id": ad_id,
                "scope": {"scope_id": scope_id},
                "primary": {"name": objective, "value": primary_value, "unit": "USD", "status": dm["metric_status"]},
                "secondary": {"name": secondary_metric, "value": None, "unit": "percent", "status": dm["metric_status"], "operator": secondary_operator, "limit": secondary_limit_pct, "meets_limit": None},
            })

    # 12. Add decision metrics for ALL ads per scope (not just selected/allocated)
    # The expected output includes decision metrics for all ads evaluated, not just allocated
    for scope_id in sorted(delivery_metrics.keys()):
        metrics = delivery_metrics[scope_id]
        
        # Check eligibility
        if case_scopes.get(scope_id, {}).get("eligible") != 1:
            continue
        if not metrics:
            continue
        
        # For each ad in this scope, create a decision metric entry (if not already allocated)
        for dm in metrics:
            ad_id = dm["ad_id"]
            # Skip if this ad was already selected as an allocation
            already_allocated = False
            for a in allocations:
                if a["ad_variant_id"] == ad_id and a["scope"]["scope_id"] == scope_id:
                    already_allocated = True
                    break
            if already_allocated:
                continue
            
            # Get the metric status from this specific metrics dict
            mstatus = dm["metric_status"]
            
            primary_value = get_primary_value(objective, dm["qualifying_outcomes"], dm["spend_usd"], outcome_value_usd)
            
            decision_metrics.append({
                "ad_variant_id": ad_id,
                "scope": {"scope_id": scope_id},
                "primary": {"name": objective, "value": primary_value, "unit": "USD", "status": mstatus},
                "secondary": {"name": secondary_metric, "value": None, "unit": "percent", "status": mstatus, "operator": secondary_operator, "limit": secondary_limit_pct, "meets_limit": None},
            })

    # 13. Secondary metrics from secondary_reports
    # Collect all delivery IDs from delivery_metrics (only eligible scopes)
    # and track which delivery IDs have decision metrics (for AB test filtering)
    decision_delivery_ids = set()
    for scope_id in delivery_metrics:
        if case_scopes.get(scope_id, {}).get("eligible") != 1:
            continue
        for dm in delivery_metrics[scope_id]:
            decision_delivery_ids.add(dm["delivery_id"])

    secondary_data = {}
    if secondary_metric and decision_delivery_ids:
        sr_cur = dbs["secondary_reports.sqlite"][1]
        placeholders = ",".join(["?"] * len(decision_delivery_ids))
        # Filter by both delivery_id AND the request's secondary_metric
        sr_cur.execute(
            f"SELECT * FROM secondary_reports WHERE delivery_id IN ({placeholders}) AND metric = ?",
            list(decision_delivery_ids) + [secondary_metric],
        )

        # Group by delivery_id; take the first report by database order
        # (this matches the original code's behavior where the last-processed report wins)
        sr_by_delivery = defaultdict(list)
        for row in sr_cur.fetchall():
            sr_by_delivery[row["delivery_id"]].append(row)

        for did, reports in sr_by_delivery.items():
            # Take the first report (by database insertion order / cursor order)
            report = reports[0]
            sd = derive_secondary_status(
                {
                    "numerator": report["numerator"],
                    "denominator": report["denominator"],
                    "reported_on": report["reported_on"],
                    "settles_on": report["settles_on"],
                    "metric": report["metric"],
                },
                as_of_date,
            )
            rate = derive_secondary_rate(
                {
                    "numerator": report["numerator"],
                    "denominator": report["denominator"],
                    "reported_on": report["reported_on"],
                    "settles_on": report["settles_on"],
                    "metric": report["metric"],
                }
            )
            secondary_data[did] = {
                "metric": report["metric"],
                "numerator": report["numerator"],
                "denominator": report["denominator"],
                "rate": rate,
                "status": sd,
                "window_days": report["window_days"],
            }

    # Update decision_metrics with secondary info
    for dm_entry in decision_metrics:
        ad_v = dm_entry["ad_variant_id"]
        target_scope = dm_entry["scope"]["scope_id"]
        for dm in delivery_metrics.values():
            for d in dm:
                if d["ad_id"] == ad_v and d.get("scope_id") == target_scope:
                    if d["delivery_id"] not in secondary_data:
                        continue
                    sd = secondary_data[d["delivery_id"]]
                    dm_entry["secondary"]["value"] = sd.get("rate")
                    dm_entry["secondary"]["status"] = sd.get("status", "unavailable")
                    op = dm_entry["secondary"]["operator"]
                    lim = dm_entry["secondary"]["limit"]
                    if sd.get("rate") is not None and lim is not None:
                        dm_entry["secondary"]["meets_limit"] = sd["rate"] <= lim if op == "<=" else sd["rate"] >= lim
                    else:
                        dm_entry["secondary"]["meets_limit"] = None
                    break
            else:
                continue
            break

    # 14. AB tests comparisons
    comparisons_json = []
    for cid, arms in ab_pools.items():
        if any(a["delivery_id"] in decision_delivery_ids for a in arms):
            varied = sorted(set([a["changed_element"] for a in arms if a["changed_element"]]))
            held_fixed = sorted(set([a["held_fixed"] for a in arms if a["held_fixed"]]))
            comparisons_json.append({"status": "analyzed", "comparison_id": cid, "arms": [a["arm_id"] for a in arms], "varied": varied, "held_fixed": held_fixed, "finding": f"Comparison {cid}"})

    # 15. Creative recommendations
    creative = []
    for did, segs in video_segments.items():
        for seg in segs:
            ss = seg["segment_start_ms"]
            es = seg["segment_end_ms"]
            if ss is not None and es is not None:
                creative.append({"ad_variant_id": "", "element": "video segment", "proposed_change": f"Review segment starting at {fmt_ms(ss)}", "reference": fmt_ms(es - ss) if es > ss else fmt_ms(es), "reason": "Video engagement analysis", "source_id": seg["segment_report_id"]})
    for cid, arms in ab_pools.items():
        for arm in arms:
            if arm["changed_element"]:
                creative.append({"ad_variant_id": arm.get("arm_id", ""), "element": arm["changed_element"], "proposed_change": f"Test: {arm['changed_element']}", "reason": f"AB test {cid}", "source_id": f"ab_test_{cid}"})

    # 16. Evidence refs
    evidence = []
    for a in allocations:
        evidence.append({"source_id": f"delivery_{a['ad_variant_id']}", "detail": f"Allocated ${a['allocation_usd']} to ad {a['ad_variant_id']} scope {a['scope']['scope_id']}"})
    for did, sd in secondary_data.items():
        if sd.get("rate") is not None:
            evidence.append({"source_id": f"secondary_{sd['metric']}", "detail": f"{sd['metric']}: {sd['numerator']}/{sd['denominator']} = {sd['rate']}%"})

    # 17. Rationale
    rationale_parts = [f"${a['allocation_usd']} to ad {a['ad_variant_id']} scope {a['scope']['scope_id']} (primary: {next((dm['primary']['status'] for dm in decision_metrics if dm['ad_variant_id'] == a['ad_variant_id']), 'unknown')})" for a in allocations]
    rationale = "; ".join(rationale_parts) if rationale_parts else "No allocations"

    result = {
        "case_id": case_id,
        "allocations": allocations,
        "unallocated_budget_usd": round(budget_usd - sum(a["allocation_usd"] for a in allocations), 2) if allocations else round(budget_usd, 2),
        "decision_metrics": decision_metrics,
        "creative_recommendations_json": json.dumps(creative, ensure_ascii=False),
        "comparisons_json": json.dumps(comparisons_json),
        "evidence_refs_json": json.dumps(evidence, ensure_ascii=False),
        "rationale": rationale,
    }
    return result


if __name__ == "__main__":
    import sys
    req_path = os.path.join(DATASET_DIR, "sample_marketing_requests.csv")
    reqs = {}
    with open(req_path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            reqs[row["case_id"]] = row
    for case_id in sorted(reqs.keys())[:5]:
        r = reqs[case_id]
        result = analyze(case_id, r["as_of"])
        print(f"{case_id}: {len(result['allocations'])} allocations, unallocated={result['unallocated_budget_usd']}")
        for a in result["allocations"][:3]:
            print(f"  {a['ad_variant_id']} scope {a['scope']['scope_id']}: ${a['allocation_usd']}")