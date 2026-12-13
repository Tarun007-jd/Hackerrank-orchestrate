import sys
import os
import asyncio
from dotenv import load_dotenv
from pathlib import Path

load_dotenv()  # Load .env from repo root

sys.path.insert(0, 'code')
from google import genai
from google.genai import types

async def main():
    client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
    
    # Test with ad_06 - apple holiday assortment image
    image_path = Path('dataset/media/target/apple-holiday-assortment-1332346628909092.jpg')
    print(f'Image exists: {image_path.exists()}')
    
    binary_data = image_path.read_bytes()
    part = types.Part(
        inline_data=types.Blob(data=binary_data, mime_type='image/jpeg')
    )
    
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
    
    parts = [types.Part(inline_data=types.Blob(data=binary_data, mime_type='image/jpeg'))]
    parts.append(types.Part(text=prompt))
    
    contents = [types.Content(role='user', parts=parts)]
    
    response = await client.models.generate_content(
        model='gemini-3.5-flash-lite',
        contents=contents,
        config=types.GenerateContentConfig(temperature=0.0, response_mime_type='application/json', response_schema={
            'type': 'object',
            'properties': {
                'headline': {'type': 'string'},
                'on_screen_text': {'type': 'string'},
                'spoken_audio': {'type': 'string'},
                'visual_scenes': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'description': {'type': 'string'},
                            'start_timestamp': {'type': 'string'},
                            'end_timestamp': {'type': 'string'},
                        },
                        'required': ['description', 'start_timestamp', 'end_timestamp'],
                    },
                },
                'offers_claims': {'type': 'string'},
                'language': {'type': 'string'},
                'cta': {'type': 'string'},
            },
            'required': ['ad_id'],
        }),
    )
    
    print(f'Response text: {response.text if hasattr(response, "text") else "No text"}')
    if hasattr(response, 'usage_metadata'):
        print(f'Usage: {response.usage_metadata}')

asyncio.run(main())
