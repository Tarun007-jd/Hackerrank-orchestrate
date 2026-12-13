import sys
import os
import json
import asyncio
from pathlib import Path

sys.path.insert(0, 'code')

from creative_indexer import build_creative_index
from google import genai

async def main():
    # Ensure .env is loaded
    from dotenv import load_dotenv
    load_dotenv()
    
    # Create a client instance
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    
    # These are the ad_ids for the first 5 cases
    # case_01: ad_12, ad_13
    # case_02: ad_04, ad_05
    # case_03: ad_06
    # case_04: ad_16
    # case_05: ad_21, ad_23
    ad_ids = ['ad_12', 'ad_13', 'ad_04', 'ad_05', 'ad_06', 'ad_16', 'ad_21', 'ad_23']
    
    print(f'Building creative index for ad_ids: {ad_ids}')
    index = await build_creative_index(client, ad_ids=ad_ids, resume=True)
    
    # Print the creative index
    creative_index_path = Path('code/cache/creative_index.json')
    if creative_index_path.is_file():
        with open(creative_index_path, 'r', encoding='utf-8') as f:
            index = json.load(f)
        
        print(f'Creative index has {sum(len(v) for v in index.values())} entries across {len(index)} media stems')
        
        # Print 2 sample entries
        count = 0
        for stem, entries in index.items():
            for entry in entries:
                if count < 2:
                    print(f'\n--- Sample entry {count+1} ---')
                    print(f'Stem: {stem}')
                    a_id = entry.get('ad_id', '')
                    head = entry.get('headline', '')[:80]
                    ost = entry.get('on_screen_text', '')[:80]
                    sa = entry.get('spoken_audio', '')[:80]
                    vs = entry.get('visual_scenes', [])
                    oc = entry.get('offers_claims', '')[:80]
                    lang = entry.get('language', '')
                    cta = entry.get('cta', '')
                    print(f'Ad ID: {a_id}')
                    print(f'Headline: {head}')
                    print(f'On-screen text: {ost}')
                    print(f'Spoken audio: {sa}')
                    print(f'Visual scenes: {vs}')
                    print(f'Offers/claims: {oc}')
                    print(f'Language: {lang}')
                    print(f'CTA: {cta}')
                    count += 1
                    if count >= 2:
                        break
            if count >= 2:
                break
    else:
        print(f'Creative index not found at {creative_index_path}')

asyncio.run(main())
