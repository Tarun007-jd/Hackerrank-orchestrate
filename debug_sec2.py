import sqlite3
conn = sqlite3.connect(r'E:\Orchestrate\hackerrank-orchestrate-december26\dataset\secondary_reports.sqlite')
cur = conn.cursor()

# Get all secondary reports for seven_day_uninstall_rate
cur.execute("SELECT * FROM secondary_reports WHERE metric = 'seven_day_uninstall_rate'")
rows = cur.fetchall()
print(f'Total seven_day_uninstall_rate reports: {len(rows)}')
print('First 10:')
for r in rows[:10]:
    print(r)

# Check unique delivery_ids
delivery_ids = set(r[1] for r in rows)
print(f'\nUnique delivery_ids: {len(delivery_ids)}')

# Check if any have NULL numerator
null_num = [r for r in rows if r[3] is None]
print(f'\nReports with NULL numerator: {len(null_num)}')
for r in null_num[:5]:
    print(r)

conn.close()