#!/usr/bin/env python3
import sqlite3
import os

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
cur = conn.cursor()

# Find reports that give rate = 6.52 or 7.87
cur.execute("SELECT * FROM secondary_reports WHERE metric = 'seven_day_uninstall_rate'")
all_reports = cur.fetchall()

print("Reports and their rates:")
for r in all_reports:
    rid, did, metric, num, denom, window, reported_on, settles_on = r
    if num is not None and denom is not None and denom != 0:
        rate = round(num / denom * 100, 2)
    else:
        rate = None
    print(f"  {rid}: {did}, num={num}, denom={denom}, rate={rate}, reported_on={reported_on}, settles_on={settles_on}")

conn.close()