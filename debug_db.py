import sqlite3, os
DATASET_DIR = os.path.join('E:\\Orchestrate\\hackerrank-orchestrate-december26', 'dataset')
conn = sqlite3.connect(os.path.join(DATASET_DIR, 'secondary_reports.sqlite'))
cur = conn.cursor()
cur.execute("SELECT * FROM secondary_reports WHERE delivery_id IN ('delivery_01', 'delivery_02', 'delivery_03', 'delivery_04')")
rows = cur.fetchall()
print(f'Column names: {[desc[0] for desc in cur.description]}')
for r in rows:
    print(f'  report_id={r[0]}, delivery_id={r[1]}, metric={r[2]}, numerator={r[3]}, denominator={r[4]}, window_days={r[5]}, reported_on={r[6]}, settles_on={r[7]}')
conn.close()