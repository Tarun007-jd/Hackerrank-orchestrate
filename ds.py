import sqlite3
conn = sqlite3.connect(r'E:\Orchestrate\hackerrank-orchestrate-december26\dataset\secondary_reports.sqlite')
cur = conn.cursor()
cur.execute('SELECT sql FROM sqlite_master WHERE type="table" AND name="secondary_reports"')
print('Schema:', cur.fetchone()[0])
cur.execute('SELECT * FROM secondary_reports LIMIT 5')
rows = cur.fetchall()
print('\nFirst 5 rows columns:', [desc[0] for desc in cur.description])
for r in rows:
    print(r)
conn.close()