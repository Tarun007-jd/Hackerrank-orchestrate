import sqlite3
from pathlib import Path
from datetime import datetime

DATASET_DIR = Path("E:/Orchestrate/hackerrank-orchestrate-december26/dataset")

# Parse the first 5 cases from sample_marketing_requests.csv
import csv
reqs = {}
with open(DATASET_DIR / "sample_marketing_requests.csv", encoding="utf-8") as f:
    reader = csv.DictReader(f)
    for row in reader:
        reqs[row["case_id"]] = row

print("First 5 cases:")
for i in range(1, 6):
    case_id = f"case_{i:02d}"
    if case_id in reqs:
        r = reqs[case_id]
        print(f"  {case_id}: budget={r['budget_usd']}, objective={r['objective']}, secondary={r['secondary_metric']}")
    else:
        print(f"  {case_id}: NOT FOUND")

# Now find ad_ids for each case through the databases
# We need to go through the full pipeline: case -> case_scopes -> deliveries -> outcomes -> ad_limits -> ads

# Load all dbs
db_paths = {
    "case_scopes": DATASET_DIR / "case_scopes.sqlite",
    "delivery_report": DATASET_DIR / "delivery_report.sqlite",
    "outcome_reports": DATASET_DIR / "outcome_reports.sqlite",
    "ad_limits": DATASET_DIR / "ad_limits.sqlite",
    "ads": DATASET_DIR / "ads.sqlite",
    "ab_tests": DATASET_DIR / "ab_tests.sqlite",
    "secondary_reports": DATASET_DIR / "secondary_reports.sqlite",
    "video_segment_metrics": DATASET_DIR / "video_segment_metrics.sqlite",
}

dbs = {}
for name, path in db_paths.items():
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM {name}")
    rows = cur.fetchall()
    dbs[name] = {"conn": conn, "cur": cur, "rows": rows}
    # Don't close yet - we'll use them

# For each of the first 5 cases, find the associated ads
for case_id in ["case_01", "case_02", "case_03", "case_04", "case_05"]:
    print(f"\n{case_id}:")
    # Find scope_ids for this case
    case_scopes = dbs["case_scopes"]
    eligible_scopes = []
    for row in case_scopes["rows"]:
        if row["eligible"] == 1:
            eligible_scopes.append(row["scope_id"])
    
    print(f"  Eligible scopes: {eligible_scopes}")
    
    # Find deliveries for these scopes as of the case's as_of date
    as_of_str = reqs[case_id]["as_of"]
    
    delivery_report = dbs["delivery_report"]
    deliveries = []
    for row in delivery_report["rows"]:
        if row["scope_id"] in eligible_scopes and row["delivery_date"] <= as_of_str:
            deliveries.append(row["delivery_id"])
    
    print(f"  Deliveries (<= {as_of_str}): {deliveries[:10]}...")  # show first 10
    
    # Find outcome reports for these deliveries
    outcome_reports = dbs["outcome_reports"]
    outcome_keys = set()
    for did in deliveries:
        for row in outcome_reports["rows"]:
            if row["delivery_id"] == did:
                outcome_keys.add((row["delivery_id"], row["event"]))
    
    print(f"  Outcome keys: {len(outcome_keys)}")

# Clean up
for name, db in dbs.items():
    db["conn"].close()

print("\nDone!")
