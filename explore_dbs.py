import sqlite3, os

dataset_dir = "dataset"
for db in ['case_scopes.sqlite', 'ad_limits.sqlite', 'ads.sqlite', 'delivery_report.sqlite', 'outcome_reports.sqlite', 'secondary_reports.sqlite', 'ab_tests.sqlite', 'video_segment_metrics.sqlite']:
    path = os.path.join(dataset_dir, db)
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = cur.fetchall()
    print(f'=== {db} ===')
    for t in tables:
        tname = t[0]
        cur.execute(f'PRAGMA table_info({tname})')
        cols = cur.fetchall()
        print(f'  {tname}: {[(c[1],c[2]) for c in cols]}')
        cur.execute(f'SELECT COUNT(*) FROM {tname}')
        print(f'  rows: {cur.fetchone()[0]}')
    conn.close()
    print()
