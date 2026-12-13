import sqlite3
import os
from collections import defaultdict
from datetime import datetime

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

def parse_date(s):
    if s is None or s == "":
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()

conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
conn.row_factory = sqlite3.Row
cur = conn.cursor()

# Get all seven_day_uninstall_rate reports for case_01
cur.execute("SELECT * FROM secondary_reports WHERE metric = 'seven_day_uninstall_rate'")
all_sr = cur.fetchall()

# Case_01: as_of=2026-06-05, secondary_metric=seven_day_uninstall_rate
# From the delivery_report, case_01 has deliveries in various scopes
# Let's find which delivery_ids are in the decision_metrics for case_01

# First, let's see what delivery_ids have reports
delivery_ids_with_sr = set(r[1] for r in all_sr)
print(f"Delivery IDs with seven_day_uninstall_rate: {len(delivery_ids_with_sr)}")

# Group by delivery_id
sr_by_delivery = defaultdict(list)
for r in all_sr:
    sr_by_delivery[r[1]].append(r)

# Show deliveries with 1 report vs multiple
single = [did for did, reports in sr_by_delivery.items() if len(reports) == 1]
multiple = [did for did, reports in sr_by_delivery.items() if len(reports) > 1]
print(f"Deliveries with 1 report: {len(single)}")
print(f"Deliveries with multiple reports: {len(multiple)}")

# Show a few examples from each
print("\nSample deliveries with 1 report:")
for did in sorted(single)[:5]:
    r = sr_by_delivery[did][0]
    print(f"  {did}: numerator={r[3]}, denominator={r[4]}, reported_on={r[6]}, settles_on={r[7]}")

print("\nSample deliveries with multiple reports:")
for did in sorted(multiple)[:5]:
    reports = sr_by_delivery[did]
    print(f"  {did}:")
    for r in reports:
        print(f"    numerator={r[3]}, denominator={r[4]}, reported_on={r[6]}, settles_on={r[7]}")

conn.close()