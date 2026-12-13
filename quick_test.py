import sys
import os
import asyncio
import json
from pathlib import Path

sys.path.insert(0, 'code')
from creative_indexer import build_creative_index
from google import genai
from dotenv import load_dotenv

load_dotenv()

async def main():
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    # Process just ad_06
    index = await build_creative_index(client, ad_ids=['ad_06'], resume=False)
    creative_index_path = Path('code/cache/creative_index.json')
    if creative_index_path.is_file():
        with open(creative_index_path, 'r', encoding='utf-8') as f:
            index = json.load(f)
        print(json.dumps(index, indent=2)[:2000])

asyncio.run(main())
