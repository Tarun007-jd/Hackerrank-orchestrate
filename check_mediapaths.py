import sqlite3
from pathlib import Path

conn = sqlite3.connect('dataset/ads.sqlite')
conn.row_factory = sqlite3.Row
cur = conn.cursor()
cur.execute('SELECT ad_id, media_path FROM ads LIMIT 20')
for row in cur.fetchall():
    ma = row['media_path']
    p = Path(ma)
    print(f"{row['ad_id']}: media_path={ma}, stem={p.name}, suffix={p.suffix}, parent={p.parent}")
conn.close()
