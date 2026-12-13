#!/usr/bin/env python3
import os
import sqlite3
from datetime import datetime
from collections import defaultdict

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

def parse_date(s):
    if s is None or s == "":
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()

conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
cur = conn.cursor()
cur.row_factory = sqlite3.Row

# Get all seven_day_uninstall_rate reports, ordered by reported_on
cur.execute("SELECT * FROM secondary_reports WHERE metric = 'seven_day_uninstall_rate' ORDER BY reported_on")
all_reports = cur.fetchall()

# Group by delivery_id
sr_by_delivery = defaultdict(list)
for r in all_reports:
    sr_by_delivery[r["delivery_id"]].append(dict(r))

# Find all deliveries with multiple reports
multi_report_deliveries = {}
for did in sorted(sr_by_delivery.keys()):
    reports = sr_by_delivery[did]
    if len(reports) > 1:
        multi_report_deliveries[did] = reports
        # Sort by reported_on
        multi_report_deliveries[did].sort(key=lambda r: r["reported_on"])

print(f"Deliveries with multiple reports: {len(multi_report_deliveries)}")
print()

# Show details for each
for did in sorted(multi_report_deliveries.keys()):
    reports = multi_report_deliveries[did]
    print(f"delivery {did}: {len(reports)} reports")
    for i, r in enumerate(reports):
        num = r["numerator"]
        denom = r["denominator"]
        r_on = r["reported_on"]
        s_on = r["settles_on"]
        window = r["window_days"]
        print(f"  report {i}: reported_on={r_on}, settles_on={s_on}, numerator={num}, denominator={denom}, window={window}")
    print()

conn.close()