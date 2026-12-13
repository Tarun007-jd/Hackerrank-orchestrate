import sys
import os
import json
from pathlib import Path

# Add code directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from code.creative_indexer import build_creative_index
from code.llm_client import call_creative

async def main():
    # These are the ad_ids for the first 5 cases
    # case_01: ad_12, ad_13
    # case_02: ad_04, ad_05
    # case_03: ad_06
    # case_04: ad_16
    # case_05: ad_21, ad_23
    ad_ids = ["ad_12", "ad_13", "ad_04", "ad_05", "ad_06", "ad_16", "ad_21", "ad_23"]
    
    # Create a client instance
    from google import genai
    import os
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    
    print("Building creative index for first 5 cases ad_ids...")
    index = await build_creative_index(client, ad_ids=ad_ids, resume=True)
    
    # Print the creative index
    creative_index_path = Path("code/cache/creative_index.json")
    if creative_index_path.is_file():
        with open(creative_index_path, "r", encoding="utf-8") as f:
            index = json.load(f)
        
        print(f"\nCreative index has {sum(len(v) for v in index.values())} entries across {len(index)} media stems")
        
        # Print 2 sample entries
        count = 0
        for stem, entries in index.items():
            for entry in entries:
                if count < 2:
                    print(f"\n--- Sample entry {count+1} ---")
                    print(f"Stem: {stem}")
                    print(f"Ad ID: {entry.get('ad_id')}")
                    print(f"Headline: {entry.get('headline', '')[:80]}")
                    print(f"On-screen text: {entry.get('on_screen_text', '')[:80]}")
                    print(f"Spoken audio: {entry.get('spoken_audio', '')[:80]}")
                    print(f"Visual scenes: {entry.get('visual_scenes', [])}")
                    print(f"Offers/claims: {entry.get('offers_claims', '')[:80]}")
                    print(f"Language: {entry.get('language')}")
                    print(f"CTA: {entry.get('cta', '')}")
                    count += 1
                    if count >= 2:
                        break
            if count >= 2:
                break
    else:
        print(f"Creative index not found at {creative_index_path}")

asyncio.run(main())
