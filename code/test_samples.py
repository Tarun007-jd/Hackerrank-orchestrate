#!/usr/bin/env python3
"""
Test script: run db_engine.py across ALL 37 sample requests,
compare computed metrics/statuses/caps against dataset/sample_output.csv,
and print a summary of exact matches vs. any discrepancies.
"""

import json
import csv
import os
import sys

DATASET_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "dataset")
CODE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "code")

sys.path.insert(0, CODE_DIR)

from db_engine import analyze
from verifier import safe_json_parse, verify_output


def load_sample_requests():
    req_path = os.path.join(DATASET_DIR, "sample_marketing_requests.csv")
    reqs = {}
    with open(req_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            reqs[row["case_id"]] = row
    return reqs


def load_sample_output():
    out_path = os.path.join(DATASET_DIR, "sample_output.csv")
    rows = {}
    with open(out_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows[row["case_id"]] = row
    return rows, out_path


def compare_decisions(case_id, result, expected_row):
    """Compare decision metrics between computed and expected results."""
    issues = []
    exp_metrics = safe_json_parse(expected_row.get("decision_metrics_json", "[]"))
    computed_metrics = result.get("decision_metrics", [])
    
    # Check allocation counts
    comp_allocs = result.get("allocations", [])
    exp_allocs_raw = safe_json_parse(expected_row.get("allocations_json", "[]"))
    
    issues.append(f"  allocations: computed={len(comp_allocs)}, expected={len(exp_allocs_raw) if exp_allocs_raw else 0}")
    
    # Check unallocated budget
    comp_unalloc = result.get("unallocated_budget_usd", 0)
    try:
        exp_unalloc = float(expected_row.get("unallocated_budget_usd", 0))
        match = abs(comp_unalloc - exp_unalloc) < 0.01
        issues.append(f"  unallocated_budget_usd: computed={comp_unalloc}, expected={exp_unalloc}, match={match}")
    except:
        issues.append(f"  unallocated_budget_usd: compute/convert error")
    
    # Check primary metric values and statuses
    if exp_metrics and computed_metrics:
        for cm in exp_metrics:
            cm_ad = cm.get("ad_variant_id", "")
            cm_scope = cm.get("scope", {}).get("scope_id", "") if isinstance(cm.get("scope"), dict) else ""
            # Find matching computed metric
            found = False
            for cdm in computed_metrics:
                ca_ad = cdm.get("ad_variant_id", "")
                ca_scope = cdm.get("scope", {}).get("scope_id", "") if isinstance(cdm.get("scope"), dict) else ""
                if ca_ad == cm_ad and ca_scope == cm_scope:
                    found = True
                    # Check primary value
                    p_val_c = cdm.get("primary", {}).get("value")
                    p_val_e = cm.get("primary", {}).get("value")
                    p_match = True
                    if p_val_c is not None and p_val_e is not None:
                        p_match = round(p_val_c, 2) == round(p_val_e, 2)
                    elif p_val_c != p_val_e:
                        p_match = False
                    
                    # Check primary status
                    p_status_c = cdm.get("primary", {}).get("status")
                    p_status_e = cm.get("primary", {}).get("status")
                    p_status_match = p_status_c == p_status_e
                    
                    if not p_match:
                        issues.append(f"    primary value MISMATCH: computed={p_val_c}, expected={p_val_e}")
                    if not p_status_match:
                        issues.append(f"    primary status MISMATCH: computed={p_status_c}, expected={p_status_e}")
                    
                    # Check secondary
                    s_val_c = cdm.get("secondary", {}).get("value")
                    s_val_e = cm.get("secondary", {}).get("value")
                    s_status_c = cdm.get("secondary", {}).get("status")
                    s_status_e = cm.get("secondary", {}).get("status")
                    s_meets_c = cdm.get("secondary", {}).get("meets_limit")
                    s_meets_e = cm.get("secondary", {}).get("meets_limit")
                    
                    s_val_match = True
                    if s_val_c is not None and s_val_e is not None:
                        s_val_match = round(s_val_c, 2) == round(s_val_e, 2)
                    elif s_val_c != s_val_e:
                        s_val_match = False
                    
                    s_status_match = s_status_c == s_status_e
                    s_meets_match = s_meets_c == s_meets_e
                    
                    if not s_val_match:
                        issues.append(f"    secondary value MISMATCH: computed={s_val_c}, expected={s_val_e}")
                    if not s_status_match:
                        issues.append(f"    secondary status MISMATCH: computed={s_status_c}, expected={s_status_e}")
                    if s_meets_c != s_meets_e:
                        issues.append(f"    meets_limit MISMATCH: computed={s_meets_c}, expected={s_meets_e}")
                    
                    break
            if not found:
                issues.append(f"    no matching computed metric for expected: ad_variant_id={cm_ad}, scope={cm_scope}")
    
    return issues


def run_all_samples():
    requests = load_sample_requests()
    sample_rows, out_path = load_sample_output()

    contract_issues = verify_output(out_path)
    print(f"Contract verification issues: {len(contract_issues)}")
    for issue in contract_issues:
        print(f"  CONTRACT: {issue}")

    print(f"\n{'='*60}")
    print(f"Running db_engine across all 37 sample requests")
    print(f"{'='*60}")

    results = []
    for case_id in sorted(requests.keys()):
        r = requests[case_id]
        as_of = r["as_of"]
        print(f"\n--- {case_id} ---")
        print(f"  as_of={as_of}, budget={r['budget_usd']}, objective={r['objective']}")

        try:
            result = analyze(case_id, as_of)
            results.append((case_id, result, None))

            if case_id in sample_rows:
                expected = sample_rows[case_id]
                issues = compare_decisions(case_id, result, expected)
                for issue in issues:
                    print(issue)
        except Exception as e:
            print(f"  ERROR: {e}")
            import traceback
            traceback.print_exc()
            results.append((case_id, None, str(e)))

    print(f"\n{'='*60}")
    success = sum(1 for r in results if r[2] is None)
    print(f"SUMMARY: {success}/{len(results)} cases ran without errors")
    print(f"{'='*60}")

    error_count = sum(1 for r in results if r[2] is not None)
    print(f"Errors: {error_count}/{len(results)}")
    print(f"Successes: {success}/{len(results)}")

    # Budget math check
    budget_ok = 0
    budget_total = 0
    for case_id, result, err in results:
        if err:
            continue
        try:
            req = requests[case_id]
            budget = float(req["budget_usd"])
            allocated = sum(float(a.get("allocation_usd", 0) or 0) for a in result.get("allocations", []))
            unallocated = result.get("unallocated_budget_usd", 0)
            total = round(allocated + unallocated, 2)
            expected = round(budget, 2)
            if total == expected:
                budget_ok += 1
            budget_total += 1
        except:
            pass
    print(f"\nBudget math correct: {budget_ok}/{budget_total}")


if __name__ == "__main__":
    run_all_samples()