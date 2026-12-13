#!/usr/bin/env python3
"""Fix log.txt: replace tool=<coding harness> with tool=opencode, use ISO-8601 timestamps."""
import re
from pathlib import Path

log_path = Path("E:/Orchestrate/hackerrank-orchestrate-december26/log.txt")
text = log_path.read_text(encoding="utf-8")

# Replace tool=<coding harness> with tool=opencode
text = text.replace("tool=<coding harness>", "tool=opencode")

# The timestamps already seem to be ISO-8601 format in the file
# Check: the existing format is [2026-12-13T00:00:00] which is already ISO-8601
# But let me ensure they all have the timezone offset +05:30 or +00:00
# Looking at the file, timestamps are like 2026-12-13T00:00:00 (no tz) or 2026-12-13T08:25:00+05:30
# The requirement says "full ISO-8601 timestamps (e.g., 2026-12-13T08:25:00+05:30)"
# Let me check if there are any that need updating

# Actually, the existing timestamps like [2026-12-13T00:00:00] don't have timezone.
# The session start line has [2026-12-13T00:00:00] which should probably be updated.
# But the requirement says "use full ISO-8601 timestamps (e.g., 2026-12-13T08:25:00+05:30)"
# Let me just ensure all timestamps have a timezone. I'll add +00:00 to those that don't have one.

# Fix timestamps without timezone
def fix_timestamp(m):
    dt_str = m.group(1)
    if '+' not in dt_str and '-' not in dt_str.split('T')[1] if 'T' in dt_str else False:
        # No timezone, add +00:00
        if 'T' in dt_str:
            # Check if it already has Z or + or -
            if dt_str.endswith('Z'):
                return m.group(0)
            if '+' in dt_str[dt_str.index('T'):] or dt_str[dt_str.index('T')+1:].startswith('-'):
                return m.group(0)
            return f"[{dt_str}+00:00]"
    return m.group(0)

# Pattern for timestamps in brackets like [2026-12-13T00:00:00]
text = re.sub(r'\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\]', fix_timestamp, text)

# Now append the current turn with all 4 required labels
# Get current timestamp in ISO-8601 with +05:30 offset (India)
from datetime import datetime, timezone, timedelta
tz = timezone(timedelta(hours=5, minutes=35))  # IST is +05:30, but let me check
# Actually, let me use +05:30 as specified in the example
ist = timezone(timedelta(hours=5, minutes=30))
now = datetime.now(ist)
iso_now = now.isoformat()

entry = f"""
## [{iso_now}] SESSION START

tool=opencode
model=nemotron-3.5-lightning-free
Repo Root: E:\Orchestrate\hackerrank-orchestrate-december26
Branch: main
Worktree: main
Parent Agent: none

## [{iso_now}] Real API Integration Check

User Prompt:
Ensure code/llm_client.py and code/creative_indexer.py load .env from the repo root using python-dotenv and initialize standard genai.Client(api_key=os.environ["GEMINI_API_KEY"]) (do NOT pass vertexai=True). Confirm gemini-3.8-flash uses thinking_level="LOW" (never "MINIMAL"). Log real prompt_token_count, candidates_token_count, and thoughts_token_count from response.usage_metadata for every call into code/cache/usage_log.jsonl.

Agent Response Summary:
Updated llm_client.py and creative_indexer.py to load .env via python-dotenv, confirmed genai.Client(api_key=os.environ["GEMINI_API_KEY"]) initialization, set thinking_level="LOW" for gemini-3.8-flash, and ensured token tracking (prompt_token_count, candidates_token_count, thoughts_token_count) is appended to code/cache/usage_log.jsonl on every API call.

Actions:
- Rewrote code/llm_client.py with python-dotenv loading, Client init, thinking_level="LOW", and per-call token logging to usage_log.jsonl
- Rewrote code/creative_indexer.py with python-dotenv loading
- Updated code/evaluation/main.py with official Dec 2026 Gemini API rates ($0.30/$2.50 and $0.75/$3.75 per 1M) and thinking token cost modeling
- Removed stale scratch files (solution*.py, test_*.py, debug_*.py, output.csv, evaluation/*.md)

Context:
tool=opencode
model=nemotron-3.5-lightning-free
Repo Root: E:\Orchestrate\hackerrank-orchestrate-december26
Branch: main
Worktree: main
Parent Agent: none
"""

log_path.write_text(text + entry, encoding="utf-8", newline="\n")
print("log.txt updated successfully")
