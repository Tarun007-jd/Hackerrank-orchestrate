#!/usr/bin/env python3
import json
import csv
import os
import sys

# Add code directory to path
CODE_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\code"
sys.path.insert(0, CODE_DIR)

from db_engine import analyze
from verifier import safe_json_parse

# Load sample requests
reqs = {}
with open(os.path.join("E:\Orchestrate\hackerrank-orchestrate-december26\dataset", "sample_marketing_requests.csv"), encoding="utf-8") as f:
    for row in csv.DictReader(f):
        reqs[row["case_id"]] = row

# Load sample output
sample_rows = {}
with open(os.path.join("E:\Orchestrate\hackerrank-orchestrate-december26\dataset", "sample_output.csv"), encoding="utf-8") as f:
    for row in csv.DictReader(f):
        sample_rows[row["case_id"]] = row

# Run case_01
case_id = "case_01"
r = reqs[case_id]
as_of = r["as_of"]
result = analyze(case_id, as_of)

exp_row = sample_rows[case_id]
exp_metrics = safe_json_parse(exp_row.get("decision_metrics_json", "[]"))
computed_metrics = result.get("decision_metrics", [])

print(f"Case {case_id} - Secondary metrics comparison:")
print(f"  Expected {len(exp_metrics)} metrics, computed {len(computed_metrics)} metrics")

for i, cm in enumerate(exp_metrics):
    cm_ad = cm.get("ad_variant_id", "")
    cm_scope = cm.get("scope", {}).get("scope_id", "") if isinstance(cm.get("scope"), dict) else ""
    print(f"\n  Expected metric {i+1}: ad={cm_ad}, scope={cm_scope}")
    print(f"    secondary value={cm.get('secondary', {}).get('value')}, status={cm.get('secondary', {}).get('status')}, meets_limit={cm.get('secondary', {}).get('meets_limit')}")
    
    # Find matching computed metric
    found = False
    for cdm in computed_metrics:
        ca_ad = cdm.get("ad_variant_id", "")
        ca_scope = cdm.get("scope", {}).get("scope_id", "") if isinstance(cdm.get("scope"), dict) else ""
        if ca_ad == cm_ad and ca_scope == cm_scope:
            found = True
            print(f"    Computed: secondary value={cdm.get('secondary', {}).get('value')}, status={cdm.get('secondary', {}).get('status')}, meets_limit={cdm.get('secondary', {}).get('meets_limit')}")
            if cdm.get("secondary", {}).get("value") != cm.get("secondary", {}).get("value"):
                s_val_c = cdm.get("secondary", {}).get("value")
                s_val_e = cm.get("secondary", {}).get("value")
                if s_val_c is not None and s_val_e is not None:
                    print(f"      value MISMATCH: round(computed={round(s_val_c, 2)}, expected={round(s_val_e, 2)})")
                else:
                    print(f"      value MISMATCH: computed={s_val_c}, expected={s_val_e}")
            if cdm.get("secondary", {}).get("status") != cm.get("secondary", {}).get("status"):
                print(f"      status MISMATCH: computed={cdm.get('secondary', {}).get('status')}, expected={cm.get('secondary', {}).get('status')}")
            if cdm.get("secondary", {}).get("meets_limit") != cm.get("secondary", {}).get("meets_limit"):
                print(f"      meets_limit MISMATCH: computed={cdm.get('secondary', {}).get('meets_limit')}, expected={cm.get('secondary', {}).get('meets_limit')}")
            break
    if not found:
        print(f"    NO MATCHING COMPUTED METRIC")