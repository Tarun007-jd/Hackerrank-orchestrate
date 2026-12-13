#!/usr/bin/env python3
import sqlite3
import os
from datetime import datetime, date

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

as_of_date = date(2026, 6, 5)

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

def parse_date(s):
    if s is None or s == "":
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()

# Get secondary reports for case_01
conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
cur = conn.cursor()

# Reports for deliveries 01-04 and metric seven_day_uninstall_rate
cur.execute("SELECT * FROM secondary_reports WHERE delivery_id IN ('delivery_01','delivery_02','delivery_03','delivery_04') AND metric = 'seven_day_uninstall_rate'")
rows = cur.fetchall()

print("All secondary reports for case_01 deliveries:")
for r in rows:
    print(f"  {r}")
    status = derive_secondary_status({
        "numerator": r[3],  # numerator
        "denominator": r[4],  # denominator
        "reported_on": r[6],  # reported_on
        "settles_on": r[7],  # settles_on
    }, as_of_date)
    rate = (r[3] / r[4] * 100) if r[3] is not None and r[4] is not None and r[4] != 0 else None
    rate_rounded = round(rate, 2) if rate is not None else None
    print(f"    numerator={r[3]}, denominator={r[4]}, reported_on={r[6]}, settles_on={r[7]}")
    print(f"    rate={rate_rounded}, status={status}")
    print()

conn.close()