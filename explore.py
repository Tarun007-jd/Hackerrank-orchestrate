import os, json

for p in ["code/cache/usage_log.jsonl", "code/cache/creative_index.json", "code/traces/case_01.json"]:
    print(f"\n=== {p} ===")
    if os.path.exists(p):
        txt = open(p, encoding="utf-8", errors="replace").read()
        print(f"({len(txt)} chars)\n{txt[:700]}")
    else:
        print("MISSING")

print("\n=== code/main.py (first 90 lines) ===")
if os.path.exists("code/main.py"):
    lines = open("code/main.py", encoding="utf-8", errors="replace").readlines()
    print("".join(lines[:90]))
