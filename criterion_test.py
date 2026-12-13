#!/usr/bin/env python3
import sqlite3
import os
from datetime import datetime
from collections import defaultdict

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

def parse_date(s):
    if s is None or s == "":
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()

def derive_secondary_status(row, as_of_date):
    numerator = row["numerator"]
    denominator = row["denominator"]
    reported_on = row["reported_on"]
    settles_on = row["settles_on"]
    if denominator is None or denominator == 0:
        return "unavailable"
    if numerator is None:
        if settles_on is not None:
            sd = parse_date(settles_on)
            if sd is None:
                return "pending"
            return "partial_window" if sd > as_of_date else "pending"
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

# Test the criteria for case_01
DATASET_DIR2 = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

conn = sqlite3.connect(os.path.join(DATASET_DIR2, "secondary_reports.sqlite"))
conn.row_factory = sqlite3.Row
cur = conn.cursor()

as_of_date = parse_date("2026-06-05")

# Get all seven_day_uninstall_rate reports, ordered by reported_on
cur.execute("SELECT * FROM secondary_reports WHERE metric = 'seven_day_uninstall_rate' ORDER BY reported_on")
all_reports = cur.fetchall()

# Group by delivery_id
sr_by_delivery = defaultdict(list)
for r in all_reports:
    sr_by_delivery[r["delivery_id"]].append(dict(r))

# For case_01 deliveries
for did in ["delivery_01", "delivery_02", "delivery_03", "delivery_04"]:
    reports = sr_by_delivery[did]
    print(f"delivery {did} ({len(reports)} reports):")
    
    # Criterion 1: first by database order (reports[0])
    r1 = reports[0]
    rate1 = derive_secondary_rate({"numerator": r1["numerator"], "denominator": r1["denominator"], "reported_on": r1["reported_on"], "settles_on": r1["settles_on"], "metric": r1["metric"]})
    status1 = derive_secondary_status({"numerator": r1["numerator"], "denominator": r1["denominator"], "reported_on": r1["reported_on"], "settles_on": r1["settles_on"], "metric": r1["metric"]}, as_of_date)
    print(f"  reports[0]: rate={rate1}, status={status1}")
    
    # Criterion 2: latest by reported_on
    r2 = max(reports, key=lambda r: r["reported_on"])
    rate2 = derive_secondary_rate({"numerator": r2["numerator"], "denominator": r2["denominator"], "reported_on": r2["reported_on"], "settles_on": r2["settles_on"], "metric": r2["metric"]})
    status2 = derive_secondary_status({"numerator": r2["numerator"], "denominator": r2["denominator"], "reported_on": r2["reported_on"], "settles_on": r2["settles_on"], "metric": r2["metric"]}, as_of_date)
    print(f"  latest_by_reported_on: rate={rate2}, status={status2}")
    
    # Criterion 3: latest by reported_on <= as_of, otherwise first
    eligible = [r for r in reports if parse_date(r["reported_on"]) <= as_of_date]
    if eligible:
        r3 = max(eligible, key=lambda r: r["reported_on"])
    else:
        r3 = reports[0]
    rate3 = derive_secondary_rate({"numerator": r3["numerator"], "denominator": r3["denominator"], "reported_on": r3["reported_on"], "settles_on": r3["settles_on"], "metric": r3["metric"]})
    status3 = derive_secondary_status({"numerator": r3["numerator"], "denominator": r3["denominator"], "reported_on": r3["reported_on"], "settles_on": r3["settles_on"], "metric": r3["metric"]}, as_of_date)
    print(f"  latest<=as_of: rate={rate3}, status={status3}")
    
    # Criterion 4: first with numerator=None, otherwise first
    num_none = [r for r in reports if r["numerator"] is None]
    r4 = num_none[0] if num_none else reports[0]
    rate4 = derive_secondary_rate({"numerator": r4["numerator"], "denominator": r4["denominator"], "reported_on": r4["reported_on"], "settles_on": r4["settles_on"], "metric": r4["metric"]})
    status4 = derive_secondary_status({"numerator": r4["numerator"], "denominator": r4["denominator"], "reported_on": r4["reported_on"], "settles_on": r4["settles_on"], "metric": r4["metric"]}, as_of_date)
    print(f"  first_num_none: rate={rate4}, status={status4}")
    
    # Criterion 5: first with settles_on=None, otherwise first
    settles_none = [r for r in reports if r["settles_on"] is None]
    r5 = settles_none[0] if settles_none else reports[0]
    rate5 = derive_secondary_rate({"numerator": r5["numerator"], "denominator": r5["denominator"], "reported_on": r5["reported_on"], "settles_on": r5["settles_on"], "metric": r5["metric"]})
    status5 = derive_secondary_status({"numerator": r5["numerator"], "denominator": r5["denominator"], "reported_on": r5["reported_on"], "settles_on": r5["settles_on"], "metric": r5["metric"]}, as_of_date)
    print(f"  first_settles_none: rate={rate5}, status={status5}")
    print()

conn.close()