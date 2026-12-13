import sqlite3
import os

DATASET_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "dataset")

# Look at outcome_reports for case_01
conn = sqlite3.connect(os.path.join(DATASET_DIR, "outcome_reports.sqlite"))
cur = conn.cursor()
cur.execute("SELECT * FROM outcome_reports WHERE delivery_id IN ('delivery_01', 'delivery_02', 'delivery_03', 'delivery_04') ORDER BY reported_on DESC")
rows = cur.fetchall()
print("outcome_reports for deliveries:")
for row in rows:
    print(row)
conn.close()

# Look at secondary_reports for case_01
conn = sqlite3.connect(os.path.join(DATASET_DIR, "secondary_reports.sqlite"))
cur = conn.cursor()
cur.execute("SELECT * FROM secondary_reports WHERE delivery_id IN ('delivery_01', 'delivery_02', 'delivery_03', 'delivery_04')")
rows = cur.fetchall()
print("\nsecondary_reports for deliveries:")
for row in rows:
    print(row)
conn.close()

# Look at ab_tests
conn = sqlite3.connect(os.path.join(DATASET_DIR, "ab_tests.sqlite"))
cur = conn.cursor()
cur.execute("SELECT * FROM ab_tests WHERE comparison_id LIKE '%case_01%' OR comparison_id LIKE '%ab_test_01%'")
rows = cur.fetchall()
print("\nab_tests:")
for row in rows:
    print(row)
conn.close()

# Look at video_segment_metrics
conn = sqlite3.connect(os.path.join(DATASET_DIR, "video_segment_metrics.sqlite"))
cur = conn.cursor()
cur.execute("SELECT * FROM video_segment_metrics WHERE delivery_id IN ('delivery_01', 'delivery_02', 'delivery_03', 'delivery_04')")
rows = cur.fetchall()
print("\nvideo_segment_metrics for deliveries:")
for row in rows:
    print(row)
conn.close()