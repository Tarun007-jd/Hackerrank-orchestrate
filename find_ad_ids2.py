import sqlite3
from pathlib import Path
import csv
import json

DATASET_DIR = Path("E:/Orchestrate/hackerrank-orchestrate-december26/dataset")

# Parse the first 5 cases from sample_output.csv (to see which ad_variant_ids are used)
sample_output = {}
with open(DATASET_DIR / "sample_output.csv", encoding="utf-8") as f:
    reader = csv.DictReader(f)
    for row in reader:
        sample_output[row["case_id"]] = row

# Get the first 5 cases
for case_id in ["case_01", "case_02", "case_03", "case_04", "case_05"]:
    print(f"\n{case_id}:")
    row = sample_output.get(case_id, {})
    allocations_json = row.get("allocations_json", "[]")
    
    # Parse allocations
    try:
        alloc_data = json.loads(allocations_json)
    except:
        alloc_data = []
    
    # Extract ad_variant_ids
    ad_ids = set()
    for alloc in alloc_data:
        ad_id = alloc.get("ad_variant_id", "")
        if ad_id:
            ad_ids.add(ad_id)
    
    print(f"  Ad variant IDs from output: {sorted(ad_ids)}")

# Now query the ads database for these ad_ids
# First, let me just get all ad_ids from ads.sqlite
ads_conn = sqlite3.connect(str(DATASET_DIR / "ads.sqlite"))
ads_conn.row_factory = sqlite3.Row
ads_cur = ads_conn.cursor()
ads_cur.execute("SELECT ad_id, media_path, ad_copy, cta FROM ads")
all_ads = {row["ad_id"]: dict(row) for row in ads_cur.fetchall()}
ads_conn.close()

print(f"\nTotal ads in database: {len(all_ads)}")

# Check which of the first 5 cases' ad_ids exist in the ads database
for case_id in ["case_01", "case_02", "case_03", "case_04", "case_05"]:
    row = sample_output.get(case_id, {})
    allocations_json = row.get("allocations_json", "[]")
    try:
        alloc_data = json.loads(allocations_json)
    except:
        alloc_data = []
    
    ad_ids = set()
    for alloc in alloc_data:
        ad_id = alloc.get("ad_variant_id", "")
        if ad_id:
            ad_ids.add(ad_id)
    
    found = [aid for aid in ad_ids if aid in all_ads]
    not_found = [aid for aid in ad_ids if aid not in all_ads]
    print(f"{case_id}: found {len(found)}, not found {len(not_found)} -> {found[:5]}")

# Also check what media_paths are associated with these ads
for case_id in ["case_01", "case_02", "case_03", "case_04", "case_05"]:
    row = sample_output.get(case_id, {})
    allocations_json = row.get("allocations_json", "[]")
    try:
        alloc_data = json.loads(allocations_json)
    except:
        alloc_data = []
    
    ad_ids = set()
    for alloc in alloc_data:
        ad_id = alloc.get("ad_variant_id", "")
        if ad_id:
            ad_ids.add(ad_id)
    
    for ad_id in ad_ids:
        if ad_id in all_ads:
            media = all_ads[ad_id].get("media_path", "")
            print(f"{case_id} ad_{ad_id}: media_path = {media}")

print("\nDone!")
