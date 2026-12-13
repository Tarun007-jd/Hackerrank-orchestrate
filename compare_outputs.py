import csv
import json

# Read sample_5.csv (generated)
with open(r'E:\Orchestrate\hackerrank-orchestrate-december26\code\cache\sample_5.csv', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    generated = list(reader)

# Read sample_output.csv (expected)
with open(r'E:\Orchestrate\hackerrank-orchestrate-december26\dataset\sample_output.csv', encoding='utf-8') as f:
    reader = csv.DictReader(f)
    expected = list(reader)

print(f"Generated rows: {len(generated)}")
print(f"Expected rows: {len(expected)}")
print()

# Compare first 5 cases
for i in range(min(5, len(generated))):
    g = generated[i]
    e = expected[i] if i < len(expected) else None
    
    case_id = g['case_id']
    print(f"=== Case {case_id} ===")
    
    # Compare key fields
    for field in ['case_id', 'unallocated_budget_usd']:
        g_val = g.get(field, '')
        e_val = e.get(field, '') if e else 'N/A'
        match = g_val == e_val
        print(f"  {field}: generated={g_val}, expected={e_val}, match={match}")
    
    # Compare allocations_json (simplified)
    g_alloc = g.get('allocations_json', '')
    e_alloc = e.get('allocations_json', '') if e else 'N/A'
    try:
        g_alloc_parsed = json.loads(g_alloc)
        e_alloc_parsed = json.loads(e_alloc) if e_alloc else None
        if e_alloc_parsed:
            g_alloc_keys = sorted(set(k for a in g_alloc_parsed for k in a.keys()))
            e_alloc_keys = sorted(set(k for a in e_alloc_parsed for k in a.keys()))
            print(f"  allocations_json keys match: {g_alloc_keys == e_alloc_keys}")
            if g_alloc_keys != e_alloc_keys:
                print(f"    generated keys: {g_alloc_keys}")
                print(f"    expected keys: {e_alloc_keys}")
    except:
        print(f"  allocations_json: parse error for generated")
    
    # Compare decision_metrics_json
    g_metrics = g.get('decision_metrics_json', '')
    e_metrics = e.get('decision_metrics_json', '') if e else 'N/A'
    print(f"  decision_metrics_json: generated length={len(g_metrics)}, expected length={len(e_metrics) if e else 'N/A'}")
    
    print()

# Also show a side-by-side for case_01
print("=== Side-by-side case_01 ===")
g = generated[0]  # case_01
e = expected[0] if len(expected) > 0 else None
if e:
    print(f"Generated allocations_json: {g['allocations_json'][:100]}...")
    print(f"Expected allocations_json:  {e['allocations_json'][:100]}...")
    g_alloc = json.loads(g['allocations_json'])
    e_alloc = json.loads(e['allocations_json'])
    print(f"Generated allocations: {g_alloc}")
    print(f"Expected allocations:  {e_alloc}")
    
    # Compare unallocated_budget_usd
    print(f"Generated unallocated_budget_usd: {g['unallocated_budget_usd']}")
    print(f"Expected unallocated_budget_usd: {e['unallocated_budget_usd']}")
