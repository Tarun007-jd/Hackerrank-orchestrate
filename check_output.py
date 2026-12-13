import csv
from pathlib import Path

with open(Path('code/cache/sample_5.csv'), 'r', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    for row in reader:
        print('case_id:', row['case_id'])
