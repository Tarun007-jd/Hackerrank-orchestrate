import csv
with open(r'E:\Orchestrate\hackerrank-orchestrate-december26\dataset\marketing_requests.csv', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    case_ids = [row['case_id'] for row in reader]
print(f'Total rows: {len(case_ids)}')
print(f'case_01 in file: {"case_01" in case_ids}')
print(f'case_02 in file: {"case_02" in case_ids}')
print(f'case_03 in file: {"case_03" in case_ids}')
print(f'case_04 in file: {"case_04" in case_ids}')
print(f'case_05 in file: {"case_05" in case_ids}')

# Also check sample file
with open(r'E:\Orchestrate\hackerrank-orchestrate-december26\dataset\sample_marketing_requests.csv', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    sample_ids = [row['case_id'] for row in reader]
print(f'Sample total rows: {len(sample_ids)}')
print(f'case_01 in sample: {"case_01" in sample_ids}')
print(f'case_02 in sample: {"case_02" in sample_ids}')
print(f'case_03 in sample: {"case_03" in sample_ids}')
print(f'case_04 in sample: {"case_04" in sample_ids}')
print(f'case_05 in sample: {"case_05" in sample_ids}')
