import sys
import os
import json
import sqlite3
import asyncio
from pathlib import Path

sys.path.insert(0, 'code')

from creative_indexer import _get_media_files, _is_image, _part_from_bytes_image
from google import genai
from google.genai import types
from dotenv import load_dotenv

load_dotenv()

async def main():
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    
    ad_ids = ['ad_06']
    
    # Manually trace what build_creative_index does
    ADS_SQLITE_PATH = Path('dataset/ads.sqlite')
    CODE_DIR = Path('code')
    CACHE_DIR = CODE_DIR / 'cache'
    CREATIVE_INDEX_PATH = CACHE_DIR / 'creative_index.json'
    DATASET_DIR = Path('dataset')
    MEDIA_DIR = DATASET_DIR / 'media'
    
    conn = sqlite3.connect(str(ADS_SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    placeholders = ",".join(["?"] * len(ad_ids))
    cur.execute(f"SELECT ad_id, media_path, ad_copy, cta FROM ads WHERE ad_id IN ({placeholders})", ad_ids)
    ads_rows = cur.fetchall()
    conn.close()
    
    print(f'Ads found: {len(ads_rows)}')
    for row in ads_rows:
        print(f'  ad_id={row["ad_id"]}, media_path={row["media_path"]}')
    
    # Build media files map
    media_files = _get_media_files(MEDIA_DIR)
    print(f'Media files in directory: {len(media_files)}')
    for stem, path in list(media_files.items())[:5]:
        print(f'  {stem}: {path.name}')
    
    # Group ads by media file
    ads_by_media = {}
    for row in ads_rows:
        media_path = Path(row["media_path"]) if row["media_path"] else None
        if not media_path or not media_path.exists():
            print(f'  Skipping {row["ad_id"]}: no media path or file does not exist')
            continue
        stem = media_path.name
        if stem not in ads_by_media:
            ads_by_media[stem] = []
        ads_by_media[stem].append({
            "ad_id": row["ad_id"],
            "media_path": str(media_path),
            "ad_copy": row["ad_copy"] or "",
            "cta": row["cta"] or "",
        })
    
    print(f'Ads by media: {len(ads_by_media)} media stems')
    for stem, ad_list in ads_by_media.items():
        print(f'  {stem}: {len(ad_list)} ads - {ad_list[0]["ad_id"]}')
    
    # Try analyzing one ad
    if ads_by_media:
        stem, ad_list = next(iter(ads_by_media.items()))
        ad_id = ad_list[0]["ad_id"]
        media_path = Path(ad_list[0]["media_path"])
        
        print(f'\nAnalyzing ad {ad_id} from {media_path}')
        
        # Build parts
        parts = [_part_from_bytes_image(media_path)] if _is_image(media_path) else []
        
        # Add text prompt
        prompt = """
You are analyzing a marketing advertisement. Extract the following information and return as JSON:
1. "headline": The main headline or on-screen text title (if any).
2. "on_screen_text": Any other text visible on screen throughout the ad.
3. "spoken_audio": Description of any spoken voiceover or audio (if any).
4. "visual_scenes": An array of visual scene descriptions, each with "description", "start_timestamp", "end_timestamp" in MM:SS format.
5. "offers_claims": Any offers, claims, discounts, or value propositions stated in the ad.
6. "language": The primary language of the ad copy/audio (e.g., "en", "es", "fr").
7. "cta": The call-to-action text or intent (e.g., "Shop Now", "Learn More", "Download").

Return ONLY valid JSON. No prose, no explanations.
"""
        
        parts.append(types.Part(text=prompt))
        
        # Configure
        config = types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema={
                "type": "object",
                "properties": {
                    "headline": {"type": "string"},
                    "on_screen_text": {"type": "string"},
                    "spoken_audio": {"type": "string"},
                    "visual_scenes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": {"type": "string"},
                                "start_timestamp": {"type": "string"},
                                "end_timestamp": {"type": "string"},
                            },
                            "required": ["description", "start_timestamp", "end_timestamp"],
                        },
                    },
                    "offers_claims": {"type": "string"},
                    "language": {"type": "string"},
                    "cta": {"type": "string"},
                },
                "required": ["ad_id"],
            },
        )
        
        contents = [types.Content(role="user", parts=parts)]
        
        response = await client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=config,
        )
        
        print(f'Response: {response.text if hasattr(response, "text") else "No text"}')
        if hasattr(response, 'usage_metadata'):
            um = response.usage_metadata
            print(f'Usage: prompt={um.prompt_token_count}, candidates={um.candidates_token_count}, thoughts={getattr(um, "thought_token_count", "N/A")}')

asyncio.run(main())
