#!/usr/bin/env python3
"""
Gemini client wrapper (google-genai SDK).

Features
--------
- Real token accounting: every call appends prompt / candidate / thought token
  counts from ``response.usage_metadata`` to ``code/cache/usage_log.jsonl``.
- Tool (function) calling declarations for the multi-turn agent loop.
- Structured JSON output via ``response_schema``.
- RPM pacing plus exponential backoff with jitter on 429 / 5xx responses.
- ``.env`` is loaded from the repository root, with a fallback to ``code/.env``.
- Uses stdlib ``datetime.now(timezone.utc)`` (no pytz dependency).
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths / .env loading
# ---------------------------------------------------------------------------

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent

_ENV_CANDIDATES = [REPO_ROOT / ".env", CODE_DIR / ".env"]
for _env_path in _ENV_CANDIDATES:
    if _env_path.is_file():
        load_dotenv(dotenv_path=_env_path, override=False)

from google import genai
from google.genai import types

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_FALLBACK_MODELS = (
    "gemini-3.1-flash-lite,"
    "gemini-2.5-flash-lite,"
    "gemini-3.6-flash,"
    "gemini-4-hydrogen,"
    "gemini-3-flash-preview,"
    "gemini-3.5-flash-lite"
)


def _parse_model_list(raw: str, fallback: str = DEFAULT_FALLBACK_MODELS) -> List[str]:
    source = raw.strip() if raw and raw.strip() else fallback
    models: List[str] = []
    for item in source.split(","):
        name = item.strip()
        if name and name not in models:
            models.append(name)
    return models


GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
AGENT_MODELS = _parse_model_list(os.environ.get("AGENT_MODELS", ""), DEFAULT_FALLBACK_MODELS)
CREATIVE_MODELS = _parse_model_list(os.environ.get("CREATIVE_MODELS", ""), DEFAULT_FALLBACK_MODELS)
EVAL_MODELS = _parse_model_list(os.environ.get("EVAL_MODELS", ""), DEFAULT_FALLBACK_MODELS)
CREATIVE_MODEL = os.environ.get("CREATIVE_MODEL", "").strip() or CREATIVE_MODELS[0]
AGENT_MODEL = os.environ.get("AGENT_MODEL", "").strip() or AGENT_MODELS[0]
EVAL_MODEL = os.environ.get("EVAL_MODEL", "").strip() or EVAL_MODELS[0]
CONCURRENCY = int(os.environ.get("CONCURRENCY", "3") or 3)
RPM_LIMIT = int(os.environ.get("RPM_LIMIT", "14") or 14)

STAGE_FALLBACK_MODELS: Dict[str, List[str]] = {
    "agent": AGENT_MODELS,
    "creative": CREATIVE_MODELS,
    "eval": EVAL_MODELS,
}

# Runtime set of models exhausted (e.g. daily/RPD 429 quota) or unavailable for this run.
_exhausted_models: set[str] = set()


def get_exhausted_models() -> List[str]:
    """Return sorted list of models marked exhausted during this run."""
    return sorted(_exhausted_models)


def mark_model_exhausted(model: str) -> None:
    """Mark a model as exhausted for the remainder of this run."""
    if model and model not in _exhausted_models:
        _exhausted_models.add(model)
        print(f"[QUOTA] Marked {model} exhausted for this run; failing over.")

_client: Optional[genai.Client] = None


def get_client() -> genai.Client:
    """Return a lazily-created google-genai client.

    Raises a clear error only when a model call is actually attempted, so
    offline tools (verifier, evaluation report) can still import this module.
    """
    global _client
    if _client is None:
        if not GEMINI_API_KEY:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to the repository root .env "
                "(see code/.env.example)."
            )
        _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


# ---------------------------------------------------------------------------
# Token usage log
# ---------------------------------------------------------------------------

USAGE_LOG_PATH = CODE_DIR / "cache" / "usage_log.jsonl"


def _append_usage_log(
    model: str,
    stage: str,
    prompt_tokens: int,
    completion_tokens: int,
    thought_tokens: int = 0,
    latency_ms: Optional[float] = None,
    case_id: Optional[str] = None,
) -> None:
    """Append one usage record to the JSONL token log."""
    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "stage": stage,
        "case_id": case_id,
        "prompt_token_count": int(prompt_tokens or 0),
        "candidates_token_count": int(completion_tokens or 0),
        "thoughts_token_count": int(thought_tokens or 0),
        "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
    }
    USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(USAGE_LOG_PATH, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# Backwards-compatible alias used by older helper modules.
append_usage_log = _append_usage_log


# ---------------------------------------------------------------------------
# RPM pacing
# ---------------------------------------------------------------------------

class RpmLimiter:
    """Space out call starts so we never exceed RPM_LIMIT requests/minute."""

    def __init__(self, rpm: int):
        self.rpm = max(1, int(rpm))
        self.min_interval = 60.0 / self.rpm
        self._last_call = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            needed = self.min_interval - (now - self._last_call)
            if needed > 0:
                await asyncio.sleep(needed)
            self._last_call = time.monotonic()


_rpm_limiter: Optional[RpmLimiter] = None


def get_rpm_limiter() -> RpmLimiter:
    global _rpm_limiter
    if _rpm_limiter is None:
        _rpm_limiter = RpmLimiter(RPM_LIMIT)
    return _rpm_limiter


# ---------------------------------------------------------------------------
# Retry with exponential backoff + jitter
# ---------------------------------------------------------------------------

_RETRY_MARKERS = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "rate limit",
    "resource exhausted",
    "resource_exhausted",
    "deadline",
    "timeout",
    "temporarily unavailable",
    "internal error",
    "unavailable",
)

_DAILY_QUOTA_MARKERS = (
    "perday",
    "per_day",
    "per day",
    "requestsperday",
    "generate_requests_per_day",
    "rpd",
    "daily",
    "limit: 0",
    "freetier",
)

_UNAVAILABLE_MODEL_MARKERS = (
    "404",
    "not_found",
    "not found",
    "is not supported",
    "permission_denied",
    "403",
)


def _is_retryable(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in _RETRY_MARKERS)


def _is_429(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(
        marker in text
        for marker in ("429", "resource exhausted", "resource_exhausted", "rate limit")
    )


def _is_daily_exhausted(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return _is_429(exc) and any(marker in text for marker in _DAILY_QUOTA_MARKERS)


def _is_model_unavailable(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in _UNAVAILABLE_MODEL_MARKERS)


def _resolve_candidates(
    model: Optional[str],
    stage: str,
    fallback_models: Optional[List[str]] = None,
) -> List[str]:
    base = list(fallback_models) if fallback_models is not None else list(
        STAGE_FALLBACK_MODELS.get(stage, AGENT_MODELS)
    )
    if model and fallback_models is None:
        return [model] + [m for m in base if m != model]
    if model and model not in base:
        return [model] + base
    return base


async def resilient_call(
    coro: Callable[[], Awaitable[Any]],
    *,
    max_retries: int = 5,
    base_backoff: float = 1.0,
    max_backoff: float = 30.0,
    jitter: float = 0.25,
) -> Any:
    last_exception: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            return await coro()
        except Exception as exc:  # noqa: BLE001 - classified below
            last_exception = exc
            if attempt >= max_retries or not _is_retryable(exc):
                raise
            backoff = min(base_backoff * (2 ** (attempt - 1)), max_backoff)
            await asyncio.sleep(backoff + random.uniform(0, jitter * backoff))
    raise last_exception  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Request building helpers
# ---------------------------------------------------------------------------

def _build_tools(tool_declarations: Optional[List[Dict[str, Any]]]) -> Optional[List[types.Tool]]:
    """Convert plain dict declarations into a google-genai Tool."""
    if not tool_declarations:
        return None
    declarations = []
    for spec in tool_declarations:
        declarations.append(
            types.FunctionDeclaration(
                name=spec["name"],
                description=spec.get("description", ""),
                parameters_json_schema=spec.get("parameters")
                or {"type": "object", "properties": {}},
            )
        )
    return [types.Tool(function_declarations=declarations)]


def _model_supports_thinking(model: str) -> bool:
    """gemini-3.8-flash family supports thinking_level; lite models do not need it."""
    return "3.8-flash" in model


def _extract_function_calls(response: Any) -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            fc = getattr(part, "function_call", None)
            if fc is not None:
                calls.append(
                    {
                        "name": fc.name,
                        "args": dict(fc.args or {}),
                        "id": getattr(fc, "id", None),
                    }
                )
    return calls


def _extract_text(response: Any) -> str:
    chunks: List[str] = []
    for candidate in getattr(response, "candidates", None) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            if getattr(part, "text", None):
                chunks.append(part.text)
    return "".join(chunks)


def _extract_usage(response: Any) -> Dict[str, int]:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {"prompt_token_count": 0, "candidates_token_count": 0, "thoughts_token_count": 0}
    return {
        "prompt_token_count": int(getattr(usage, "prompt_token_count", 0) or 0),
        "candidates_token_count": int(getattr(usage, "candidates_token_count", 0) or 0),
        "thoughts_token_count": int(getattr(usage, "thoughts_token_count", 0) or 0),
    }


# ---------------------------------------------------------------------------
# Core model call
# ---------------------------------------------------------------------------

async def call_model(
    model: Optional[str],
    contents: Any,
    *,
    system_instruction: str = "",
    stage: str = "agent",
    temperature: float = 0.2,
    structured_schema: Optional[Dict[str, Any]] = None,
    json_mode: bool = False,
    tool_declarations: Optional[List[Dict[str, Any]]] = None,
    thinking_level: Optional[str] = None,
    max_output_tokens: Optional[int] = None,
    case_id: Optional[str] = None,
    fallback_models: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Call Gemini once with automatic multi-model failover on 429/quota exhaustion.

    The installed google-genai SDK exposes a synchronous ``generate_content``;
    we run it in a worker thread so concurrent cases do not block the event
    loop.
    """
    limiter = get_rpm_limiter()
    candidates = _resolve_candidates(model, stage, fallback_models)
    last_exception: Optional[Exception] = None

    async def _invoke_once(active_model: str) -> Dict[str, Any]:
        config_kwargs: Dict[str, Any] = {"temperature": temperature}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if structured_schema:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = structured_schema
        elif json_mode:
            config_kwargs["response_mime_type"] = "application/json"
        if max_output_tokens:
            config_kwargs["max_output_tokens"] = max_output_tokens

        tools = _build_tools(tool_declarations)
        if tools:
            config_kwargs["tools"] = tools
            config_kwargs["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="AUTO")
            )

        if thinking_level and _model_supports_thinking(active_model):
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=thinking_level
            )

        config = types.GenerateContentConfig(**config_kwargs)

        start = time.monotonic()
        response = await asyncio.to_thread(
            get_client().models.generate_content,
            model=active_model,
            contents=contents,
            config=config,
        )
        latency_ms = (time.monotonic() - start) * 1000

        usage = _extract_usage(response)
        _append_usage_log(
            model=active_model,
            stage=stage,
            prompt_tokens=usage["prompt_token_count"],
            completion_tokens=usage["candidates_token_count"],
            thought_tokens=usage["thoughts_token_count"],
            latency_ms=latency_ms,
            case_id=case_id,
        )

        content = None
        candidates_list = getattr(response, "candidates", None) or []
        if candidates_list:
            content = getattr(candidates_list[0], "content", None)

        return {
            # Backwards-compatible keys
            "response": _extract_text(response),
            "prompt_tokens": usage["prompt_token_count"],
            "completion_tokens": usage["candidates_token_count"],
            "thought_tokens": usage["thoughts_token_count"],
            # Multi-turn agent keys
            "text": _extract_text(response),
            "function_calls": _extract_function_calls(response),
            "content": content,
            "raw": response,
            "usage": usage,
            "latency_ms": latency_ms,
            "model": active_model,
            "stage": stage,
        }

    for active_model in candidates:
        if active_model in _exhausted_models:
            continue

        rate_limit_retries = 0
        transient_retries = 0
        while True:
            if active_model in _exhausted_models:
                break
            await limiter.wait()
            try:
                return await _invoke_once(active_model)
            except Exception as exc:  # noqa: BLE001 - classified below
                last_exception = exc
                if _is_429(exc):
                    if _is_daily_exhausted(exc) or rate_limit_retries >= 2:
                        mark_model_exhausted(active_model)
                        break
                    rate_limit_retries += 1
                    await asyncio.sleep(1.5 * rate_limit_retries + random.uniform(0, 0.5))
                    continue
                if _is_model_unavailable(exc):
                    mark_model_exhausted(active_model)
                    break
                if _is_retryable(exc) and transient_retries < 3:
                    transient_retries += 1
                    backoff = min(1.0 * (2 ** (transient_retries - 1)), 15.0)
                    await asyncio.sleep(backoff + random.uniform(0, 0.25 * backoff))
                    continue
                if _is_retryable(exc):
                    print(
                        f"[FAILOVER] {active_model} failed after {transient_retries} "
                        f"transient retries ({type(exc).__name__}); failing over."
                    )
                    break
                raise

    raise RuntimeError(
        f"All models in fallback list failed or exhausted ({', '.join(candidates)}): "
        f"{last_exception}"
    )


# ---------------------------------------------------------------------------
# Convenience wrappers
# ---------------------------------------------------------------------------

async def call_creative(contents: Any, **kwargs: Any) -> Dict[str, Any]:
    kwargs.setdefault("stage", "creative")
    kwargs.setdefault("fallback_models", CREATIVE_MODELS)
    return await call_model(CREATIVE_MODELS[0], contents, **kwargs)


async def call_agent(contents: Any, **kwargs: Any) -> Dict[str, Any]:
    kwargs.setdefault("stage", "agent")
    kwargs.setdefault("thinking_level", "LOW")
    kwargs.setdefault("fallback_models", AGENT_MODELS)
    return await call_model(AGENT_MODELS[0], contents, **kwargs)


async def call_eval(contents: Any, **kwargs: Any) -> Dict[str, Any]:
    kwargs.setdefault("stage", "eval")
    kwargs.setdefault("fallback_models", EVAL_MODELS)
    return await call_model(EVAL_MODELS[0], contents, **kwargs)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_json_response(text: str) -> Optional[Any]:
    """Best-effort JSON parse that tolerates markdown fences and prose."""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Scan for the first balanced JSON object/array.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = cleaned.find(opener)
        if start == -1:
            continue
        depth = 0
        in_string = False
        escape = False
        for idx in range(start, len(cleaned)):
            ch = cleaned[idx]
            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(cleaned[start : idx + 1])
                    except json.JSONDecodeError:
                        break
    return None
