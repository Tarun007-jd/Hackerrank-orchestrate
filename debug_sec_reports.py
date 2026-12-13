#!/usr/bin/env python3
import sqlite3
import os

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
cur = conn.cursor()

# Get column names
cur.execute("PRAGMA table_info(secondary_reports)")
cols = cur.fetchall()
print("Column names:")
for c in cols:
    print(f"  {c[1]} ({c[2]})")

print("\n---\n")

# Get all reports - just a sample
cur.execute("SELECT * FROM secondary_reports LIMIT 5")
rows = cur.fetchall()
print("\nSample reports (first 5):")
for r in rows:
    print(r)

print("\n---\n")

# Find reports related to case_01 delivery IDs
# First, let's see what delivery_ids exist
cur.execute("SELECT DISTINCT delivery_id FROM secondary_reports ORDER BY delivery_id")
delivery_ids = [r[0] for r in cur.fetchall()]
print(f"\nTotal distinct delivery_ids: {len(delivery_ids)}")

# Print first 20
print("First 20 delivery_ids:", delivery_ids[:20])

# Check for specific metrics
cur.execute("SELECT DISTINCT metric FROM secondary_reports ORDER BY metric")
metrics = [r[0] for r in cur.fetchall()]
print(f"\nTotal distinct metrics: {len(metrics)}")
print("Metrics:", metrics[:20])

conn.close()