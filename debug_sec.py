import sqlite3
import os

DATASET_DIR = r"E:\Orchestrate\hackerrank-orchestrate-december26\dataset"

db_path = os.path.join(DATASET_DIR, 'secondary_reports.sqlite')
conn = sqlite3.connect(db_path)
cur = conn.cursor()

# Get table schema
cur.execute('SELECT sql FROM sqlite_master WHERE type="table" AND name="secondary_reports"')
print('Schema:', cur.fetchone()[0])

# Get all rows
cur.execute('SELECT * FROM secondary_reports')
rows = cur.fetchall()
print('\nAll rows columns:', [desc[0] for desc in cur.description])
for r in rows:
    print(r)

conn.close()