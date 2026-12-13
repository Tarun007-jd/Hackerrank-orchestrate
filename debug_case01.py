#!/usr/bin/env python3
import sqlite3
import os

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

conn2 = sqlite3.connect(os.path.join(DATASET_DIR, "delivery_report.sqlite"))
cur2 = conn2.cursor()

as_of = "2026-06-05"
cur2.execute("SELECT * FROM delivery_report WHERE delivery_date <= ?", (as_of,))
all_deliveries = cur2.fetchall()

scope_110_deliveries = []
scope_29_deliveries = []
for d in all_deliveries:
    did = d[0]
    sid = d[1]
    aid = d[8]
    if sid == "scope_110":
        scope_110_deliveries.append((did, aid))
    elif sid == "scope_29":
        scope_29_deliveries.append((did, aid))

f = open("debug_ads.txt", "w", encoding="utf-8")
f.write("scope_110 deliveries with ad_id:\n")
for did, aid in scope_110_deliveries:
    f.write(f"  {did} -> ad_{aid}\n")
f.write("scope_29 deliveries with ad_id:\n")
for did, aid in scope_29_deliveries:
    f.write(f"  {did} -> ad_{aid}\n")
f.close()

conn2.close()