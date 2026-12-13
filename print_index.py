import json
from pathlib import Path

data = json.load(open('code/cache/creative_index.json'))
for stem, entries in data.items():
    for entry in entries:
        a_id = entry.get('ad_id', '')
        head = entry.get('headline', '')[:60]
        print('Ad ID:', a_id, 'Headline:', head, 'Stem:', stem)

# Print 2 sample entries
print('\n--- Sample entries ---')
count = 0
for stem, entries in data.items():
    for entry in entries:
        if count < 2:
            print('\n--- Sample entry', count+1, '---')
            print('Stem:', stem)
            a_id = entry.get('ad_id', '')
            print('Ad ID:', a_id)
            head = entry.get('headline', '')[:80]
            print('Headline:', head)
            ost = entry.get('on_screen_text', '')[:80]
            print('On-screen text:', ost)
            sa = entry.get('spoken_audio', '')[:80]
            print('Spoken audio:', sa)
            vs = entry.get('visual_scenes', [])
            print('Visual scenes:', vs)
            oc = entry.get('offers_claims', '')[:80]
            print('Offers/claims:', oc)
            lang = entry.get('language', '')
            print('Language:', lang)
            cta = entry.get('cta', '')
            print('CTA:', cta)
            count += 1
        if count >= 2:
            break

# Check which expected ads are missing
expected = {'ad_12', 'ad_13', 'ad_04', 'ad_05', 'ad_06', 'ad_16', 'ad_21', 'ad_23'}
found = set()
for stem, entries in data.items():
    for entry in entries:
        found.add(entry.get('ad_id', ''))
missing = expected - found
print('\nExpected ads:', sorted(expected))
print('Found ads:', sorted(found))
print('Missing ads:', sorted(missing))
