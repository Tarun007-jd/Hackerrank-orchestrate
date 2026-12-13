import sqlite3
from pathlib import Path
import csv

DATASET_DIR = Path("E:/Orchestrate/hackerrank-orchestrate-december26/dataset")

# Parse the first 5 cases from sample_marketing_requests.csv
reqs = {}
with open(DATASET_DIR / "sample_marketing_requests.csv", encoding="utf-8") as f:
    reader = csv.DictReader(f)
    for row in reader:
        reqs[row["case_id"]] = row

# Get ad_ids for the first 5 cases by going through the database pipeline
db_paths = {
    "case_scopes": DATASET_DIR / "case_scopes.sqlite",
    "delivery_report": DATASET_DIR / "delivery_report.sqlite",
    "outcome_reports": DATASET_DIR / "outcome_reports.sqlite",
    "ad_limits": DATASET_DIR / "ad_limits.sqlite",
    "ads": DATASET_DIR / "ads.sqlite",
}

dbs = {}
for name, path in db_paths.items():
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM {name}")
    rows = cur.fetchall()
    dbs[name] = {"conn": conn, "cur": cur, "rows": rows}

# For each of the first 5 cases, find associated ad_ids
for case_id in ["case_01", "case_02", "case_03", "case_04", "case_05"]:
    print(f"\n{case_id}:")
    r = reqs[case_id]
    as_of = r["as_of"]
    
    # Get eligible scopes
    case_scopes = dbs["case_scopes"]
    eligible = [row["scope_id"] for row in case_scopes["rows"] if row["eligible"] == 1]
    
    # Get deliveries for eligible scopes as of as_of
    dr_cur = dbs["delivery_report"]["cur"]
    dr_cur.execute(
        "SELECT delivery_id FROM delivery_report WHERE scope_id IN ({}) AND delivery_date <= ?".format(
            ",".join(["?"] * len(eligible))), eligible + [as_of]
    )
    deliveries = [row["delivery_id"] for row in dr_cur.fetchall()]
    
    # Get outcome reports for these deliveries
    or_cur = dbs["outcome_reports"]["cur"]
    or_cur.execute(
        "SELECT DISTINCT delivery_id FROM outcome_reports WHERE delivery_id IN ({}) AND reported_on <= ?".format(
            ",".join(["?"] * len(deliveries))), deliveries + [as_of]
    )
    deliv_with_outcomes = [row["delivery_id"] for row in or_cur.fetchall()]
    
    # Get ad_limits for these deliveries and as_of
    al_cur = dbs["ad_limits"]["cur"]
    al_cur.execute(
        "SELECT DISTINCT ad_id FROM ad_limits WHERE reported_on <= ? AND effective_on <= ?", 
        [as_of, as_of]
    )
    ad_ids_from_limits = [row["ad_id"] for row in al_cur.fetchall()]
    
    # Also get ads that have deliveries in the eligible scopes
    # We need to find ads -> ad_limits -> deliveries path
    # Actually, let's just get all ads and see which ones are relevant
    
    # Get all ad_ids from ad_limits
    all_ad_ids = [row["ad_id"] for row in al_cur.fetchall()]
    
    # Now find which of these ads are associated with our deliveries
    # by checking which deliveries they apply to
    relevant_ad_ids = set()
    for ad_id in all_ad_ids:
        al_cur2 = dbs["ad_limits"]["cur"]
        al_cur2.execute(
            "SELECT delivery_id FROM ad_limits WHERE ad_id = ? AND reported_on <= ? AND effective_on <= ?",
            [ad_id, as_of, as_of]
        )
        related_deliveries = [row["delivery_id"] for row in al_cur2.fetchall()]
        # Check if any of these deliveries are in our eligible deliveries
        if any(d in deliveries for d in related_deliveries):
            relevant_ad_ids.add(ad_id)
    
    print(f"  Eligible scopes: {len(eligible)}")
    print(f"  Deliveries: {len(deliveries)}")
    print(f"  Ads from ad_limits: {len(all_ad_ids)}")
    print(f"  Relevant ads (connected to deliveries): {len(relevant_ad_ids)}")
    if relevant_ad_ids:
        print(f"  Sample relevant ad_ids: {sorted(relevant_ad_ids)[:10]}")

# Clean up
for name, db in dbs.items():
    db["conn"].close()

print("\nDone!")
