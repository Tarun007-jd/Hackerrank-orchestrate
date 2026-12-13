#!/usr/bin/env python3
"""
Creative indexer.

Inspects every unique media asset in ``dataset/media/`` once with Gemini's
multimodal input and caches a structured description in
``code/cache/creative_index.json``.

Index format (keys match ``ads.sqlite.media_path`` exactly, forward slashes)::

    {
      "media/starbucks/scheduled-pickup-123.mp4": {
        "media_path": "media/starbucks/scheduled-pickup-123.mp4",
        "ad_id": "ad_13",
        "ad_ids": ["ad_13", "ad_15"],
        "headline": "...", "on_screen_text": "...", "spoken_audio": "...",
        "visual_scenes": [{"description": ..., "start_timestamp": "00:03",
                           "end_timestamp": "00:04"}],
        "offers_claims": "...", "language": "en", "cta": "...",
        "model": "gemini-3.5-flash-lite", "indexed_at": "..."
      }
    }

Every VLM call logs real prompt / candidate / thought token counts through
``llm_client.call_model`` (which appends to ``code/cache/usage_log.jsonl``).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

CODE_DIR = Path(__file__).resolve().parent
DATASET_DIR = CODE_DIR.parent / "dataset"
CACHE_DIR = CODE_DIR / "cache"
CREATIVE_INDEX_PATH = CACHE_DIR / "creative_index.json"
ADS_SQLITE_PATH = DATASET_DIR / "ads.sqlite"
MEDIA_DIR = DATASET_DIR / "media"

import sys

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from llm_client import CREATIVE_MODELS, call_creative  # noqa: E402

# ---------------------------------------------------------------------------
# Media helpers
# ---------------------------------------------------------------------------

IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
VIDEO_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
}


def _posix(path_str: str) -> str:
    """Normalise a media path to forward slashes (matches ads.sqlite on Windows)."""
    return Path(str(path_str).replace("\\", "/")).as_posix()


def _media_key(media_path: str) -> str:
    """Canonical index key for a media path from ads.sqlite."""
    return _posix(media_path)


def _mime_type(path: Path) -> Optional[str]:
    suffix = path.suffix.lower()
    return IMAGE_MIME_TYPES.get(suffix) or VIDEO_MIME_TYPES.get(suffix)


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_MIME_TYPES


def _is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_MIME_TYPES


def _resolve_media(media_path: str) -> Optional[Path]:
    """Resolve a dataset-relative media path to an existing file."""
    if not media_path:
        return None
    candidate = DATASET_DIR / _posix(media_path)
    if candidate.is_file():
        return candidate
    candidate = MEDIA_DIR / Path(media_path).name
    if candidate.is_file():
        return candidate
    # Recursive lookup by filename as a last resort.
    name = Path(media_path).name
    for found in MEDIA_DIR.rglob(name):
        if found.is_file():
            return found
    return None


# ---------------------------------------------------------------------------
# Ad metadata
# ---------------------------------------------------------------------------

_ad_media_cache: Dict[str, str] = {}


def _load_ads() -> List[Dict[str, Any]]:
    conn = sqlite3.connect(str(ADS_SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM ads")]
    finally:
        conn.close()
    return rows


def get_media_path_for_ad(ad_id: str) -> Optional[str]:
    """Return the dataset-relative media path recorded for an ad id."""
    if ad_id in _ad_media_cache:
        return _ad_media_cache[ad_id]
    conn = sqlite3.connect(str(ADS_SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT media_path FROM ads WHERE ad_id = ?", (ad_id,)
        ).fetchone()
    finally:
        conn.close()
    if row and row["media_path"]:
        _ad_media_cache[ad_id] = _media_key(row["media_path"])
        return _ad_media_cache[ad_id]
    return None


# ---------------------------------------------------------------------------
# Index load / save / lookup
# ---------------------------------------------------------------------------

def load_creative_index() -> Dict[str, Any]:
    if not CREATIVE_INDEX_PATH.is_file():
        return {}
    with open(CREATIVE_INDEX_PATH, "r", encoding="utf-8") as f:
        index = json.load(f)
    if not isinstance(index, dict):
        return {}
    # Normalise keys on read so a cache written on Windows still matches.
    return {_posix(k): v for k, v in index.items()}


def _save_index(index: Dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CREATIVE_INDEX_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(index, f, indent=2, ensure_ascii=False)
    tmp.replace(CREATIVE_INDEX_PATH)


def _entry_ad_ids(entry: Any) -> List[str]:
    if isinstance(entry, list):  # legacy format: list of analyses
        ids: List[str] = []
        for item in entry:
            if isinstance(item, dict) and item.get("ad_id"):
                ids.append(item["ad_id"])
        return ids
    if isinstance(entry, dict):
        if entry.get("ad_ids"):
            return list(entry["ad_ids"])
        if entry.get("ad_id"):
            return [entry["ad_id"]]
    return []


def get_analysis_for_ad(
    ad_id: str, index: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    """Return the cached creative analysis for an ad id, if indexed."""
    idx = index if index is not None else load_creative_index()

    media_path = get_media_path_for_ad(ad_id)
    if media_path:
        entry = idx.get(media_path)
        if entry is None:
            entry = idx.get(Path(media_path).name)  # tolerate name-only keys
        if isinstance(entry, list):
            entry = next(
                (e for e in entry if isinstance(e, dict) and e.get("ad_id") == ad_id),
                None,
            )
        if isinstance(entry, dict):
            result = dict(entry)
            result["ad_id"] = ad_id
            return result

    # Fallback: scan entries (handles legacy caches).
    for key, entry in idx.items():
        if ad_id in _entry_ad_ids(entry):
            if isinstance(entry, list):
                for item in entry:
                    if isinstance(item, dict) and item.get("ad_id") == ad_id:
                        return dict(item)
            else:
                result = dict(entry)
                result["ad_id"] = ad_id
                result.setdefault("media_path", key)
                return result
    return None


# ---------------------------------------------------------------------------
# Gemini multimodal analysis
# ---------------------------------------------------------------------------

ANALYSIS_PROMPT = """
You are analysing one marketing advertisement asset (image or video).
Return a compact JSON object describing exactly what a viewer sees and hears.

1. "headline": the main headline or on-screen title.
2. "on_screen_text": other text visible in the asset.
3. "spoken_audio": voiceover or audio content (empty string if none).
4. "visual_scenes": array of scenes, each with:
   - "description": one sentence about what happens.
   - "start_timestamp" / "end_timestamp": MM:SS from the start of the asset.
   Always split the opening (00:00-00:05), any product demo, and the CTA.
   Use at most 6 scenes total; do not enumerate every second.
5. "offers_claims": offers, discounts, proof points or claims stated.
6. "language": primary language code (e.g. "en", "es").
7. "cta": the call to action text or intent.
8. "ad_id": the ad id supplied in the prompt.

Be precise with timestamps. Return ONLY valid JSON.
"""

ANALYSIS_SCHEMA: Dict[str, Any] = {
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
        "ad_id": {"type": "string"},
    },
    "required": ["ad_id"],
}


async def _analyze_media(
    ad_id: str,
    media_path: Path,
    *,
    ad_copy: str = "",
    cta: str = "",
) -> Dict[str, Any]:
    """Run one multimodal Gemini call for a single media asset."""
    from google.genai import types

    mime = _mime_type(media_path)
    if mime is None:
        raise ValueError(f"Unsupported media type: {media_path.suffix}")

    data = media_path.read_bytes()
    parts = []
    if mime.startswith("video/") and len(data) > 20 * 1024 * 1024:
        raise ValueError(
            f"{media_path.name} is {len(data) / 1024 / 1024:.1f} MB; "
            "too large for inline video input."
        )
    parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    parts.append(
        types.Part(
            text=(
                ANALYSIS_PROMPT
                + f"\nAd id: {ad_id}\n"
                + (f"Ad copy: {ad_copy}\n" if ad_copy else "")
                + (f"CTA: {cta}\n" if cta else "")
            )
        )
    )

    from llm_client import parse_json_response

    parsed = None
    last_error: Optional[Exception] = None
    last_model = CREATIVE_MODELS[0]
    for _attempt in range(2):
        result = await call_creative(
            contents=[types.Content(role="user", parts=parts)],
            stage="creative",
            temperature=0.0,
            structured_schema=ANALYSIS_SCHEMA,
            max_output_tokens=1400,
        )
        last_model = result.get("model") or last_model
        parsed = parse_json_response(result.get("text", ""))
        if isinstance(parsed, dict):
            break
        last_error = ValueError("Creative model did not return a JSON object")

    if not isinstance(parsed, dict):
        raise last_error or ValueError("Creative model did not return a JSON object")

    parsed["ad_id"] = ad_id
    parsed["model"] = last_model
    parsed["indexed_at"] = datetime.now(timezone.utc).isoformat()
    return parsed


# ---------------------------------------------------------------------------
# Index building
# ---------------------------------------------------------------------------

def _ads_to_index(
    ad_ids: Optional[List[str]] = None,
    campaign_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    ads = _load_ads()
    if ad_ids:
        wanted = set(ad_ids)
        ads = [a for a in ads if a["ad_id"] in wanted]
    if campaign_ids:
        wanted_campaigns = set(campaign_ids)
        ads = [a for a in ads if a["campaign_id"] in wanted_campaigns]
    return ads


async def build_creative_index(
    ad_ids: Optional[List[str]] = None,
    campaign_ids: Optional[List[str]] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Index the requested ads (all ads when no filter is given).

    Existing cache entries are reused unless ``force`` is true, so running the
    indexer repeatedly never re-pays for the same asset.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    index = {} if force else load_creative_index()
    _ad_media_cache.clear()

    ads = _ads_to_index(ad_ids, campaign_ids)

    # Group ads by their media asset so each asset is analysed only once.
    by_media: Dict[str, List[Dict[str, Any]]] = {}
    for ad in ads:
        media_path = ad.get("media_path") or ""
        if not media_path:
            continue
        key = _media_key(media_path)
        by_media.setdefault(key, []).append(ad)

    indexed_now = 0
    skipped = 0
    for key in sorted(by_media):
        group = by_media[key]
        ad_id = group[0]["ad_id"]

        existing = index.get(key)
        if existing is not None and not force:
            has_error = isinstance(existing, dict) and existing.get("_error")
            if not has_error:
                skipped += 1
                continue

        media_file = _resolve_media(key)
        if not media_file:
            print(f"[WARN] Missing media file for {key}")
            continue

        try:
            analysis = await _analyze_media(
                ad_id,
                media_file,
                ad_copy=group[0].get("ad_copy") or "",
                cta=group[0].get("cta") or "",
            )
            analysis["ad_ids"] = [a["ad_id"] for a in group]
            analysis["media_path"] = key
            index[key] = analysis
            indexed_now += 1
            print(f"[OK] Indexed {key} -> {len(group)} ad(s)")
        except Exception as exc:  # noqa: BLE001 - keep going across assets
            print(f"[ERROR] Failed to index {key}: {type(exc).__name__}: {exc}")
            index[key] = {
                "ad_id": ad_id,
                "ad_ids": [a["ad_id"] for a in group],
                "media_path": key,
                "_error": f"{type(exc).__name__}: {exc}",
                "indexed_at": datetime.now(timezone.utc).isoformat(),
            }
        _save_index(index)  # checkpoint after every asset

    _save_index(index)
    print(
        f"[INFO] Creative index: {len(index)} assets cached, "
        f"{indexed_now} newly indexed, {skipped} reused -> {CREATIVE_INDEX_PATH}"
    )
    return index


async def ensure_index_for_ads(ad_ids: List[str]) -> Dict[str, Any]:
    """Make sure the index has entries for every ad id (cached ones reused)."""
    index = load_creative_index()
    missing = []
    for ad_id in ad_ids:
        entry = get_analysis_for_ad(ad_id, index)
        if entry is None or entry.get("_error"):
            missing.append(ad_id)
    if not missing:
        return index
    return await build_creative_index(ad_ids=missing)


# ---------------------------------------------------------------------------
# Selecting ads for cases (used by the CLI)
# ---------------------------------------------------------------------------

def ad_ids_for_cases(cases_csv: Path, limit: Optional[int] = None) -> List[str]:
    """Collect client + peer ad ids needed by the first ``limit`` cases."""
    with open(cases_csv, encoding="utf-8") as f:
        requests = list(csv.DictReader(f))
    if limit:
        requests = requests[:limit]
    case_ids = [r["case_id"] for r in requests]
    campaign_ids = sorted({r["campaign_id"] for r in requests if r.get("campaign_id")})

    ad_ids: List[str] = []

    # Ads referenced by each case's own deliveries.
    conn_scopes = sqlite3.connect(str(DATASET_DIR / "case_scopes.sqlite"))
    conn_scopes.row_factory = sqlite3.Row
    conn = sqlite3.connect(str(DATASET_DIR / "delivery_report.sqlite"))
    conn.row_factory = sqlite3.Row
    try:
        for case_id in case_ids:
            scope_rows = conn_scopes.execute(
                "SELECT scope_id FROM case_scopes WHERE case_id = ?", (case_id,)
            ).fetchall()
            scope_ids = [r["scope_id"] for r in scope_rows]
            if not scope_ids:
                continue
            marks = ",".join("?" * len(scope_ids))
            rows = conn.execute(
                f"SELECT DISTINCT ad_id FROM delivery_report WHERE scope_id IN ({marks})",
                scope_ids,
            ).fetchall()
            ad_ids.extend(r["ad_id"] for r in rows)
    finally:
        conn.close()
        conn_scopes.close()

    # Peer ads sharing the campaign give the benchmark creatives.
    conn = sqlite3.connect(str(ADS_SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    try:
        for campaign_id in campaign_ids:
            rows = conn.execute(
                "SELECT ad_id FROM ads WHERE campaign_id = ? AND ad_source = 'peer'",
                (campaign_id,),
            ).fetchall()
            ad_ids.extend(r["ad_id"] for r in rows)
    finally:
        conn.close()

    return sorted(set(ad_ids))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Build the creative index")
    parser.add_argument("--ad-ids", type=str, default=None,
                        help="Comma-separated ad ids to index")
    parser.add_argument("--cases-csv", type=str, default=None,
                        help="Requests CSV; index ads needed by its first N cases")
    parser.add_argument("--limit", type=int, default=None,
                        help="With --cases-csv, number of cases to cover")
    parser.add_argument("--campaign-ids", type=str, default=None,
                        help="Comma-separated campaign ids to index")
    parser.add_argument("--force", action="store_true",
                        help="Re-index assets even when cached")
    args = parser.parse_args()

    ad_ids: Optional[List[str]] = None
    campaign_ids: Optional[List[str]] = None
    if args.ad_ids:
        ad_ids = [a.strip() for a in args.ad_ids.split(",") if a.strip()]
    if args.campaign_ids:
        campaign_ids = [c.strip() for c in args.campaign_ids.split(",") if c.strip()]
    if args.cases_csv:
        cases_path = Path(args.cases_csv)
        if not cases_path.is_file():
            cases_path = Path(__file__).resolve().parent.parent / args.cases_csv
        ad_ids = ad_ids_for_cases(cases_path, args.limit)
        print(f"[INFO] {len(ad_ids)} ads selected from {cases_path.name}")

    asyncio.run(
        build_creative_index(ad_ids=ad_ids, campaign_ids=campaign_ids, force=args.force)
    )


if __name__ == "__main__":
    main()
