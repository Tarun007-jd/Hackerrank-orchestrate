#!/usr/bin/env python3
"""
Gemini planning agent for one marketing case.

The scored path is deliberately two model calls per clean case:

1. Turn 1: Gemini calls ``get_case_dossier`` and ``inspect_creatives`` in the
   same response (parallel function calling).
2. Turn 2: Gemini returns the complete plan JSON. The local deterministic
   ``verify_plan`` check runs immediately; when it passes the loop stops
   without spending another model turn. Only a rejected plan triggers a
   repair turn.

The deterministic verifier is also used to canonicalise the factual
``decision_metrics`` entries from the dossier, so losing and pending
placements are reported with the exact precomputed values. All model turns,
tool calls, verification verdicts and real token totals are written to
``code/traces/<case_id>.json``.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from google.genai import types  # noqa: E402

from llm_client import AGENT_MODELS, call_agent, parse_json_response  # noqa: E402
from tools import (  # noqa: E402
    TOOL_DECLARATIONS,
    TOOL_REGISTRY,
    build_dossier,
    candidate_ad_ids,
)

TRACES_DIR = CODE_DIR / "traces"
TRACES_DIR.mkdir(parents=True, exist_ok=True)

MAX_TURNS = 6
MAX_REPAIRS = 1
REQUIRED_TOOLS = ["get_case_dossier", "inspect_creatives"]

OUTPUT_KEYS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SYSTEM_INSTRUCTION = """
You are a senior marketing budget analyst. You decide where a client's next
dollar goes, using only evidence dated on or before the case cutoff (as_of).

SCORED WORKFLOW - exactly two turns for a clean case:
- Turn 1: call BOTH get_case_dossier(case_id) and inspect_creatives(ad_ids,
  as_of) together in the same response. The user message supplies the case id,
  the cutoff and the full candidate ad id list. Do not inspect only one ad:
  include every candidate so funded, rejected and peer creative evidence is in
  front of you.
- Turn 2: return the complete plan as one JSON object. The harness runs the
  deterministic verify_plan check automatically; do not call verify_plan
  yourself unless you are repairing a rejected plan.

RULES:
- Fund only ads whose ad_source is "campaign" and only scopes listed in
  eligible_scope_ids. Peer ads are benchmarks, never funded.
- Use the precomputed primary values, secondary rates, statuses and caps. Do
  not invent or recompute numbers differently; quote the dossier values.
- Respect every cap: scope max_spend_usd, ad max_spend_usd, remaining_capacity
  converted to USD, and the total budget.
- Round USD amounts to 2 decimals. sum(allocation_usd) +
  unallocated_budget_usd must equal budget_usd exactly (within 1 cent).
- Never fund an ad/scope whose secondary metric fails the client's limit. A
  pending or unavailable secondary result can be described but must not be
  called a pass; prefer confirmed evidence for funded placements.
- decision_metrics must include ONE ENTRY FOR EVERY eligible campaign ad/scope
  pair in ad_scope_metrics (eligible == 1, is_peer false), not just the funded
  ones. The dossier returns reference_decision_metrics with the exact
  precomputed entries; copy them verbatim so losing and pending placements are
  reported with the correct values, statuses and limits. Never change the
  value, status, unit, operator, limit or meets_limit of a precomputed pair.
- Every key shown in the output schema must be present in every object. When a
  value cannot be reported, use JSON null - never omit the key. For a pending
  secondary metric use "value": null and "meets_limit": null.
- creative_recommendations: `element` must name the precise creative part (for
  example "opening phone shot", "headline", "CTA label", "storefront image").
  `reference` must be the exact `MM:SS–MM:SS` timestamp window for a video edit
  (for example "00:00–00:03"), or the exact image detail / line of copy that
  informed the idea. For an image asset never use a timestamp: quote the visible
  detail, headline or copy line instead. Put the record id in `source_id` (for
  example "video-segment_02", "delivery_04", "ad_13"). Say what to keep, edit
  or make and why.
- Do not include zero-dollar allocation entries; list only funded placements.
- comparisons: for a completed test in the dossier use status "analyzed" with
  its comparison_id, arm ids, varied, held_fixed and a finding that reports both
  arms' primary and secondary results. If more evidence would change today's
  decision, add one "proposed" entry with null comparison_id, arm names,
  varied, held_fixed and decision_rule.
- evidence_refs: use the real ids from the dossier (delivery_*, outcome-report_*,
  secondary-report_*, ad-limit_*, ab-test_*, video-segment_*, scope_*, ad_*)
  with a short note on what each supports. Every report id, limit id,
  comparison id and segment report id is available in the dossier.
- rationale: explain how the plan fits the goal, budget, deadline and
  secondary limit, and why any unallocated budget stays unallocated.

FINAL OUTPUT: return only one JSON object, no markdown, with exactly these
keys:
{
  "allocations": [{"ad_variant_id": "...", "scope": {"scope_id": "..."}, "allocation_usd": 0.0}],
  "unallocated_budget_usd": 0.0,
  "decision_metrics": [{"ad_variant_id": "...", "scope": {"scope_id": "..."},
      "primary": {"name": "...", "value": 0.0, "unit": "USD", "status": "confirmed"},
      "secondary": {"name": "...", "value": null, "unit": "percent", "status": "pending",
                    "operator": "<=", "limit": 0.0, "meets_limit": null}}],
  "creative_recommendations": [{"ad_variant_id": "...", "element": "...", "proposed_change": "...",
      "reference": "00:00–00:03", "reason": "...", "source_id": "video-segment_01"}],
  "comparisons": [{"status": "analyzed|proposed", "comparison_id": "...|null", "arms": ["..."],
      "varied": ["..."], "held_fixed": ["..."], "finding": "...", "decision_rule": "..."}],
  "evidence_refs": [{"source_id": "...", "detail": "..."}],
  "rationale": "..."
}
""".strip()


def build_task_prompt(case_id: str) -> str:
    dossier = build_dossier(case_id)
    brief = dossier.get("brief", {})
    question = brief.get("question", "")
    ad_ids = candidate_ad_ids(case_id)
    ad_list = ", ".join(ad_ids) if ad_ids else "none"
    return (
        f"Case: {case_id}\n"
        f"Campaign: {brief.get('campaign_id')}\n"
        f"Cutoff (as_of): {brief.get('as_of')}\n"
        f"Decision deadline: {brief.get('decision_deadline')}\n"
        f"Budget: ${brief.get('budget_usd')}\n"
        f"Primary objective: {brief.get('objective')} on {brief.get('success_event')}\n"
        f"Secondary limit: {brief.get('secondary_metric')} "
        f"{brief.get('secondary_operator')} {brief.get('secondary_limit_pct')}\n"
        f"Candidate ad ids ({len(ad_ids)}): {ad_list}\n\n"
        f"Client request:\n{question}\n\n"
        "Turn 1: call get_case_dossier(case_id) and inspect_creatives(ad_ids, "
        f"as_of) together now. Use case_id={case_id}, as_of={brief.get('as_of')} "
        f"and the full ad id list above.\n"
        "Turn 2: after both tool results arrive, return the complete plan JSON. "
        "Do not spend a turn on verify_plan; the harness verifies automatically."
    )


# ---------------------------------------------------------------------------
# Tool execution + trace helpers
# ---------------------------------------------------------------------------

def _summarise_tool_result(name: str, result: Any) -> Dict[str, Any]:
    """Compact, JSON-safe summary stored in the trace."""
    if not isinstance(result, dict):
        return {"type": type(result).__name__}
    if "error" in result and len(result) <= 2:
        return {"error": str(result["error"])[:300]}
    if name == "get_case_dossier":
        envelope = result.get("reference_allocation_envelope", {}) or {}
        return {
            "eligible_scope_ids": result.get("eligible_scope_ids", []),
            "ineligible_scope_ids": result.get("ineligible_scope_ids", []),
            "deliveries": len(result.get("deliveries", [])),
            "ad_scope_metrics": len(result.get("ad_scope_metrics", {})),
            "reference_decision_metrics": len(result.get("reference_decision_metrics", [])),
            "ab_tests": len(result.get("ab_tests", [])),
            "video_segments": len(result.get("video_segments", [])),
            "peer_benchmarks": len(result.get("peer_benchmarks", [])),
            "reference_envelope": {
                "allocations": [
                    {
                        "ad_variant_id": a.get("ad_variant_id"),
                        "scope": a.get("scope"),
                        "allocation_usd": a.get("allocation_usd"),
                    }
                    for a in envelope.get("allocations", [])
                ],
                "unallocated_budget_usd": envelope.get("unallocated_budget_usd"),
            },
        }
    if name == "inspect_creatives":
        entries = [v for v in result.values() if isinstance(v, dict)]
        return {
            "ad_ids": list(result.keys()),
            "indexed": sum(1 for v in entries if v.get("indexed")),
            "with_video_segments": sum(1 for v in entries if v.get("video_segments")),
        }
    if name == "verify_plan":
        return {
            "pass": result.get("pass"),
            "error_count": len(result.get("errors", [])),
            "errors": result.get("errors", [])[:10],
        }
    return {"keys": sorted(result.keys())[:10]}


async def _execute_tool(name: str, args: Dict[str, Any]) -> Any:
    func = TOOL_REGISTRY.get(name)
    if func is None:
        return {"error": f"Unknown tool: {name}"}
    try:
        if asyncio.iscoroutinefunction(func):
            return await func(**args)
        return func(**args)
    except TypeError as exc:
        return {"error": f"Bad arguments for {name}: {exc}"}
    except Exception as exc:  # noqa: BLE001 - surface the error to the model
        return {"error": f"{type(exc).__name__}: {exc}"}


def _canonical_plan(plan: Dict[str, Any]) -> str:
    """Identity of the decision-relevant part of a plan."""
    core = {
        "allocations": plan.get("allocations"),
        "unallocated_budget_usd": plan.get("unallocated_budget_usd"),
        "decision_metrics": plan.get("decision_metrics"),
    }
    return json.dumps(core, sort_keys=True, separators=(",", ":"), default=str)


def _normalise_plan(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Map model keys onto the output contract, without inventing values."""
    plan = dict(raw)
    aliases = {
        "creative_recommendations": "creative_recommendations",
        "creative_recommendations_json": "creative_recommendations",
        "comparisons": "comparisons",
        "comparisons_json": "comparisons",
        "evidence_refs": "evidence_refs",
        "evidence_refs_json": "evidence_refs",
    }
    for source, target in aliases.items():
        if source in plan and target not in plan:
            plan[target] = plan[source]
    for key in (
        "allocations",
        "decision_metrics",
        "creative_recommendations",
        "comparisons",
        "evidence_refs",
    ):
        if not isinstance(plan.get(key), list):
            plan[key] = []
    if not isinstance(plan.get("rationale"), str):
        plan["rationale"] = ""
    return plan


def _round_money(value: Any) -> Optional[float]:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _parse_plan_text(text: str) -> Optional[Dict[str, Any]]:
    """Parse a plan even when the model leaves a trailing comma or fence."""
    if not text:
        return None
    candidates = [text]
    # Cheap repairs for the failure modes seen from JSON-mode models:
    # markdown fences already handled by parse_json_response, stray HTML tags,
    # and trailing commas before a closing brace/bracket.
    without_tags = re.sub(r"<[^>]+>", "", text)
    candidates.append(without_tags)
    candidates.append(re.sub(r",\s*([}\]])", r"\1", without_tags))
    for candidate in candidates:
        parsed = parse_json_response(candidate)
        if isinstance(parsed, dict):
            return parsed
    return None


# ---------------------------------------------------------------------------
# Deterministic plan assembly
# ---------------------------------------------------------------------------

def _metric_pair(metric: Dict[str, Any]) -> Tuple[str, str]:
    scope = metric.get("scope") or {}
    return (
        str(metric.get("ad_variant_id") or ""),
        str(scope.get("scope_id") or "") if isinstance(scope, dict) else "",
    )


def _reference_metric_map(dossier: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    refs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for metric in dossier.get("reference_decision_metrics", []):
        pair = _metric_pair(metric)
        if pair[0] and pair[1]:
            refs[pair] = metric
    return refs


def _canonicalise_decision_metrics(
    plan: Dict[str, Any], dossier: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Use the dossier's precomputed metrics for every eligible campaign pair.

    Extra model-supplied evidence fields (spend, outcomes) are kept, but the
    factual primary/secondary values, statuses, limits and passes come from the
    deterministic dossier so losing and pending placements are never misstated.
    """
    refs = _reference_metric_map(dossier)
    model_entries = {
        _metric_pair(entry): entry
        for entry in plan.get("decision_metrics", [])
        if isinstance(entry, dict) and all(_metric_pair(entry))
    }
    merged: List[Dict[str, Any]] = []
    dropped: List[str] = []
    for pair in sorted(refs, key=lambda p: (p[1], p[0])):
        reference = refs[pair]
        entry = copy.deepcopy(model_entries.get(pair, {}))
        entry["ad_variant_id"] = pair[0]
        entry["scope"] = {"scope_id": pair[1]}
        entry["primary"] = copy.deepcopy(reference["primary"])
        entry["secondary"] = copy.deepcopy(reference["secondary"])
        merged.append(entry)
    for pair in model_entries:
        if pair not in refs:
            dropped.append(f"{pair[0]}/{pair[1]}")
    return merged, dropped


def _sanitise_allocations(
    plan: Dict[str, Any], dossier: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Keep only fundable, capped placements; fall back to the envelope."""
    budget = float(dossier["brief"].get("budget_usd") or 0)
    metrics = dossier.get("ad_scope_metrics", {})
    allocations: List[Dict[str, Any]] = []
    seen = set()
    notes: List[str] = []

    for entry in plan.get("allocations", []):
        if not isinstance(entry, dict):
            continue
        scope = entry.get("scope") or {}
        ad_id = str(entry.get("ad_variant_id") or "")
        scope_id = str(scope.get("scope_id") or "") if isinstance(scope, dict) else ""
        amount = _round_money(entry.get("allocation_usd"))
        if not ad_id or not scope_id or amount is None or amount <= 0:
            notes.append(f"dropped malformed allocation {ad_id}/{scope_id}")
            continue
        pair = (ad_id, scope_id)
        if pair in seen:
            notes.append(f"dropped duplicate allocation {ad_id}/{scope_id}")
            continue
        metric = metrics.get(f"{ad_id}|{scope_id}")
        if metric is None or metric.get("eligible") != 1 or metric.get("is_peer"):
            notes.append(f"dropped unfundable pair {ad_id}/{scope_id}")
            continue
        if metric.get("primary_status") != "confirmed":
            notes.append(f"dropped {ad_id}/{scope_id}: primary result is not confirmed")
            continue
        if metric.get("meets_secondary_limit") is False:
            notes.append(f"dropped {ad_id}/{scope_id}: secondary limit fails")
            continue
        cap = metric.get("allocation_cap_usd")
        if cap is not None and amount > float(cap) + 0.01:
            notes.append(
                f"clipped {ad_id}/{scope_id} from ${amount:.2f} to cap ${float(cap):.2f}"
            )
            amount = _round_money(min(amount, float(cap)))
        if not amount or amount <= 0:
            continue
        seen.add(pair)
        allocations.append({
            "ad_variant_id": ad_id,
            "scope": {"scope_id": scope_id},
            "allocation_usd": amount,
        })

    allocated = _round_money(sum(a["allocation_usd"] for a in allocations)) or 0.0
    fallback_used = False
    source = "model"
    if not allocations or allocated > budget + 0.01:
        envelope = dossier.get("reference_allocation_envelope", {})
        fallback = [
            {
                "ad_variant_id": a["ad_variant_id"],
                "scope": {"scope_id": a["scope"]["scope_id"]},
                "allocation_usd": _round_money(a["allocation_usd"]),
            }
            for a in envelope.get("allocations", [])
            if a.get("allocation_usd")
        ]
        if fallback:
            notes.append("used deterministic reference allocation envelope")
            allocations = fallback
            allocated = _round_money(sum(a["allocation_usd"] for a in allocations)) or 0.0
            fallback_used = True
            source = "reference_envelope"

    unallocated = _round_money(max(0.0, budget - allocated)) or 0.0
    return allocations, {
        "source": source,
        "fallback_used": fallback_used,
        "notes": notes,
        "allocated_usd": allocated,
        "unallocated_budget_usd": unallocated,
    }


def _normalise_windows(text: str) -> str:
    """Use the published en dash in MM:SS–MM:SS windows when a model used '-'."""
    return re.sub(r"(\d{2}:\d{2})-(\d{2}:\d{2})", r"\1–\2", text)


def _sanitise_creatives(
    plan: Dict[str, Any], dossier: Dict[str, Any]
) -> List[Dict[str, Any]]:
    metrics = dossier.get("ad_scope_metrics", {})
    segments_by_ad: Dict[str, List[Dict[str, Any]]] = {}
    for segment in dossier.get("video_segments", []):
        segments_by_ad.setdefault(segment.get("ad_id") or "", []).append(segment)

    creative: List[Dict[str, Any]] = []
    for entry in plan.get("creative_recommendations", []):
        if not isinstance(entry, dict):
            continue
        cleaned = dict(entry)
        for key in ("ad_variant_id", "element", "proposed_change", "reference",
                    "reason", "source_id"):
            if key not in cleaned:
                cleaned[key] = None
        for key in ("element", "proposed_change", "reference", "reason", "source_id"):
            if isinstance(cleaned.get(key), str):
                cleaned[key] = _normalise_windows(cleaned[key])
        if not cleaned.get("element") or not cleaned.get("proposed_change"):
            continue
        creative.append(cleaned)

    if not creative:
        # Deterministic fallback: keep the strongest funded creative and cite
        # its own copy, or a timestamped video window when one is available.
        funded = [a for a in plan.get("allocations", []) if a.get("allocation_usd")]
        for alloc in funded[:2]:
            ad_id = alloc["ad_variant_id"]
            scope_id = alloc["scope"]["scope_id"]
            metric = metrics.get(f"{ad_id}|{scope_id}", {})
            segment = (segments_by_ad.get(ad_id) or [None])[0]
            if segment and segment.get("window"):
                reference = segment["window"]
                source_id = segment.get("segment_report_id") or ad_id
                element = "video opening"
                change = "Keep the current opening and test a shorter cut of this retained window."
            else:
                reference = "current campaign creative"
                source_id = (metric.get("delivery_ids") or [ad_id])[0]
                element = "creative execution"
                change = "Keep this ad's current copy and CTA for the funded placement."
            creative.append({
                "ad_variant_id": ad_id,
                "element": element,
                "proposed_change": change,
                "reference": reference,
                "reason": (
                    "This is the strongest confirmed placement that passes the "
                    "client's secondary limit."
                ),
                "source_id": source_id,
            })
            break
    return creative


def _sanitise_comparisons(
    plan: Dict[str, Any], dossier: Dict[str, Any]
) -> List[Dict[str, Any]]:
    known = {comp.get("comparison_id"): comp for comp in dossier.get("ab_tests", [])}
    output: List[Dict[str, Any]] = []
    for entry in plan.get("comparisons", []):
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if status == "analyzed":
            if entry.get("comparison_id") not in known:
                continue
            if not entry.get("finding"):
                continue
        elif status != "proposed":
            continue
        cleaned = dict(entry)
        for key in ("arms", "varied", "held_fixed"):
            if not isinstance(cleaned.get(key), list):
                cleaned[key] = []
        output.append(cleaned)

    analyzed_ids = {c.get("comparison_id") for c in output if c.get("status") == "analyzed"}
    for comparison_id, comp in sorted(known.items()):
        if comparison_id in analyzed_ids:
            continue
        arms = []
        for arm in comp.get("arms", []):
            primary_unit = dossier["brief"].get("objective")
            arms.append(
                f"{arm.get('arm_id')}: ${arm.get('spend_usd')} spend, "
                f"{arm.get('qualifying_outcomes')} outcomes, "
                f"{primary_unit} {arm.get('cost_per_outcome')}, "
                f"secondary {arm.get('secondary_value')} "
                f"({arm.get('secondary_status')})"
            )
        output.append({
            "status": "analyzed",
            "comparison_id": comparison_id,
            "arms": [arm.get("arm_id") for arm in comp.get("arms", [])],
            "varied": comp.get("varied", []),
            "held_fixed": comp.get("held_fixed", []),
            "finding": (
                "Completed comparison recorded on "
                f"{comp.get('reported_on')}. " + "; ".join(arms) + "."
            ),
        })
    return output


def _fallback_evidence(dossier: Dict[str, Any], plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    refs: List[Dict[str, Any]] = []
    seen = set()

    def add(source_id: Optional[str], detail: str) -> None:
        if not source_id or source_id in seen:
            return
        seen.add(source_id)
        refs.append({"source_id": source_id, "detail": detail})

    for alloc in plan.get("allocations", []):
        pair = f"{alloc['ad_variant_id']}|{alloc['scope']['scope_id']}"
        metric = dossier.get("ad_scope_metrics", {}).get(pair, {})
        for report_id in metric.get("outcome_report_ids", []):
            add(report_id, f"Qualifying outcome report for {alloc['ad_variant_id']} in {alloc['scope']['scope_id']}.")
        for report_id in metric.get("secondary_report_ids", []):
            add(report_id, f"Secondary metric report for {alloc['ad_variant_id']} in {alloc['scope']['scope_id']}.")
        for delivery_id in metric.get("delivery_ids", []):
            add(delivery_id, f"Delivery for {alloc['ad_variant_id']} in {alloc['scope']['scope_id']}.")
    for limit in dossier.get("ad_limits", []):
        add(limit.get("limit_id"), f"Spend/capacity limit for {limit.get('ad_id')} in {limit.get('scope_id')}.")
    for comparison in dossier.get("ab_tests", []):
        add(comparison.get("comparison_id"), "Completed A/B comparison used to judge the creative change.")
    for segment in dossier.get("video_segments", []):
        add(segment.get("segment_report_id"), f"Video engagement window {segment.get('window')}.")
    for scope in dossier.get("scopes", []):
        add(scope.get("scope_id"), "Eligible placement definition and spend cap.")
    return refs


def _fallback_rationale(dossier: Dict[str, Any], plan: Dict[str, Any]) -> str:
    brief = dossier.get("brief", {})
    allocations = plan.get("allocations", [])
    allocated = sum(float(a.get("allocation_usd") or 0) for a in allocations)
    unallocated = float(plan.get("unallocated_budget_usd") or 0)
    funded = ", ".join(
        f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']:.2f})"
        for a in allocations
    ) or "no placements"
    return (
        f"The ${brief.get('budget_usd')} budget targets {brief.get('objective')} on "
        f"{brief.get('success_event')} while keeping {brief.get('secondary_metric')} "
        f"{brief.get('secondary_operator')} {brief.get('secondary_limit_pct')}. "
        f"Funded: {funded}. ${allocated:.2f} is committed and ${unallocated:.2f} "
        "stays unallocated because the remaining placements either fail the "
        "secondary limit, lack confirmed outcomes, or hit their spend/capacity caps."
    )


def _assemble_plan(raw: Dict[str, Any], dossier: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Turn a model response into a contract-safe plan with dossier evidence."""
    plan = _normalise_plan(raw)
    allocations, allocation_info = _sanitise_allocations(plan, dossier)
    metrics, dropped_metrics = _canonicalise_decision_metrics(plan, dossier)
    plan["allocations"] = allocations
    plan["unallocated_budget_usd"] = allocation_info["unallocated_budget_usd"]
    plan["decision_metrics"] = metrics
    plan["creative_recommendations"] = _sanitise_creatives(plan, dossier)
    plan["comparisons"] = _sanitise_comparisons(plan, dossier)
    plan["evidence_refs"] = [
        ref for ref in plan.get("evidence_refs", [])
        if isinstance(ref, dict) and ref.get("source_id") and ref.get("detail")
    ]
    if not plan["evidence_refs"]:
        plan["evidence_refs"] = _fallback_evidence(dossier, plan)
    if not str(plan.get("rationale") or "").strip():
        plan["rationale"] = _fallback_rationale(dossier, plan)
    info = {
        **allocation_info,
        "dropped_decision_metrics": dropped_metrics,
        "decision_metrics_source": "reference_decision_metrics",
    }
    return plan, info


def _write_trace(case_id: str, trace: Dict[str, Any]) -> None:
    path = TRACES_DIR / f"{case_id}.json"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(trace, f, indent=2, ensure_ascii=False)


def _read_trace(case_id: str) -> Optional[Dict[str, Any]]:
    path = TRACES_DIR / f"{case_id}.json"
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def delete_trace(case_id: str) -> None:
    path = TRACES_DIR / f"{case_id}.json"
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------

async def run_agent(case_id: str, *, resume: bool = False) -> Dict[str, Any]:
    """Run the tool-calling agent for one case and return the final plan."""
    if resume:
        existing = _read_trace(case_id)
        if existing and existing.get("status") == "completed" and existing.get("final_plan"):
            return existing["final_plan"]

    dossier = build_dossier(case_id)
    if dossier.get("error"):
        trace = {
            "case_id": case_id,
            "status": "error",
            "error": dossier["error"],
            "final_plan": None,
        }
        _write_trace(case_id, trace)
        raise ValueError(dossier["error"])

    ad_ids = candidate_ad_ids(case_id)
    started = time.monotonic()
    contents: List[types.Content] = [
        types.Content(role="user", parts=[types.Part(text=build_task_prompt(case_id))])
    ]

    trace: Dict[str, Any] = {
        "case_id": case_id,
        "campaign_id": dossier["brief"].get("campaign_id"),
        "as_of": dossier["brief"].get("as_of"),
        "model": AGENT_MODELS[0],
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "turns": [],
        "tool_calls": [],
        "final_plan": None,
        "verification": None,
        "assembly": None,
        "token_usage": {
            "calls": 0,
            "prompt_token_count": 0,
            "candidates_token_count": 0,
            "thoughts_token_count": 0,
        },
    }

    called_tools: List[str] = []
    last_verified: Optional[Dict[str, Any]] = None
    repairs = 0
    final_plan: Optional[Dict[str, Any]] = None
    auto_verify_count = 0

    def record_local_tool(name: str, args: Dict[str, Any], result: Any, turn: int) -> None:
        record = {
            "turn": turn,
            "name": name,
            "args": args,
            "result_summary": _summarise_tool_result(name, result),
            "local": True,
        }
        trace["tool_calls"].append(record)
        called_tools.append(name)

    for turn in range(1, MAX_TURNS + 1):
        needs_tools = [name for name in REQUIRED_TOOLS if name not in called_tools]
        call_kwargs: Dict[str, Any] = {
            "system_instruction": SYSTEM_INSTRUCTION,
            "stage": "agent",
            "temperature": 0.2,
            "thinking_level": "LOW",
            "case_id": case_id,
        }
        if needs_tools:
            call_kwargs["tool_declarations"] = TOOL_DECLARATIONS
        else:
            # Once evidence retrieval is complete the answer must be JSON.
            # JSON mode prevents stray prose/HTML fragments between objects.
            call_kwargs["json_mode"] = True
        result = await call_agent(contents, **call_kwargs)
        actual_model = result.get("model") or AGENT_MODELS[0]
        trace["model"] = actual_model

        usage = result["usage"]
        trace["token_usage"]["calls"] += 1
        trace["token_usage"]["prompt_token_count"] += usage["prompt_token_count"]
        trace["token_usage"]["candidates_token_count"] += usage["candidates_token_count"]
        trace["token_usage"]["thoughts_token_count"] += usage["thoughts_token_count"]

        turn_record: Dict[str, Any] = {
            "turn": turn,
            "model": actual_model,
            "prompt_token_count": usage["prompt_token_count"],
            "candidates_token_count": usage["candidates_token_count"],
            "thoughts_token_count": usage["thoughts_token_count"],
            "latency_ms": round(result["latency_ms"]),
            "tool_calls": [],
        }

        if result.get("content") is not None:
            contents.append(result["content"])

        function_calls = result.get("function_calls") or []
        if function_calls:
            response_parts: List[types.Part] = []
            seen_turn_tools: List[str] = []
            for call in function_calls:
                name = call["name"]
                args = call.get("args") or {}
                tool_result = await _execute_tool(name, args)
                called_tools.append(name)
                seen_turn_tools.append(name)

                record = {
                    "turn": turn,
                    "name": name,
                    "args": args,
                    "result_summary": _summarise_tool_result(name, tool_result),
                }
                if name == "verify_plan":
                    record["verification"] = tool_result
                    plan_arg = args.get("plan_json")
                    parsed_plan = _parse_plan_text(plan_arg) if isinstance(plan_arg, str) else plan_arg
                    if isinstance(parsed_plan, dict):
                        last_verified = {
                            "canon": _canonical_plan(parsed_plan),
                            "pass": bool(tool_result.get("pass")),
                            "errors": tool_result.get("errors", []),
                        }
                        trace["verification"] = {
                            "pass": bool(tool_result.get("pass")),
                            "errors": tool_result.get("errors", []),
                            "warnings": tool_result.get("warnings", []),
                        }
                trace["tool_calls"].append(record)
                turn_record["tool_calls"].append({
                    "name": name,
                    "args_summary": _summarise_tool_result(name, tool_result),
                })
                response_parts.append(
                    types.Part.from_function_response(
                        name=name, response={"result": tool_result}
                    )
                )

            # Guarantee the two evidence tools are present even if the model
            # split them across turns; running the missing one locally keeps the
            # clean path at two model calls.
            if "get_case_dossier" not in seen_turn_tools and "get_case_dossier" not in called_tools:
                local = await _execute_tool("get_case_dossier", {"case_id": case_id})
                record_local_tool("get_case_dossier", {"case_id": case_id}, local, turn)
                response_parts.append(types.Part.from_function_response(
                    name="get_case_dossier", response={"result": local}
                ))
            if "inspect_creatives" not in seen_turn_tools and "inspect_creatives" not in called_tools:
                local_args = {"ad_ids": ad_ids, "as_of": dossier["brief"].get("as_of")}
                local = await _execute_tool("inspect_creatives", local_args)
                record_local_tool("inspect_creatives", local_args, local, turn)
                response_parts.append(types.Part.from_function_response(
                    name="inspect_creatives", response={"result": local}
                ))

            contents.append(types.Content(role="user", parts=response_parts))
            trace["turns"].append(turn_record)
            continue

        text = result.get("text", "")
        turn_record["text"] = text
        trace["turns"].append(turn_record)

        # If the model answered before retrieving both evidence tools, execute
        # them locally and ask for the plan once; still only two model calls.
        missing_tools = [t for t in REQUIRED_TOOLS if t not in called_tools]
        if missing_tools:
            parts: List[types.Part] = []
            for name in missing_tools:
                if name == "get_case_dossier":
                    args = {"case_id": case_id}
                else:
                    args = {"ad_ids": ad_ids, "as_of": dossier["brief"].get("as_of")}
                local = await _execute_tool(name, args)
                record_local_tool(name, args, local, turn)
                parts.append(types.Part.from_function_response(
                    name=name, response={"result": local}
                ))
            parts.append(types.Part(text=(
                "Both evidence tools are now complete. Return the complete plan "
                "JSON now. Do not call more tools."
            )))
            contents.append(types.Content(role="user", parts=parts))
            continue

        plan = _parse_plan_text(text)
        if not isinstance(plan, dict):
            contents.append(types.Content(role="user", parts=[types.Part(
                text=(
                    "Return the final plan now as a single JSON object with keys "
                    "allocations, unallocated_budget_usd, decision_metrics, "
                    "creative_recommendations, comparisons, evidence_refs, rationale. "
                    "No prose and no markdown."
                )
            )]))
            continue

        assembled, assembly_info = _assemble_plan(plan, dossier)
        trace["assembly"] = assembly_info

        # Local automatic verification: this is the only verifier call on the
        # clean path, so a passing plan never spends an extra LLM turn.
        verification = await _execute_tool(
            "verify_plan",
            {"case_id": case_id, "plan_json": json.dumps(assembled, ensure_ascii=False)},
        )
        auto_verify_count += 1
        called_tools.append("verify_plan")
        trace["tool_calls"].append({
            "turn": turn,
            "name": "verify_plan",
            "args": {"case_id": case_id, "plan_json": "<auto-verified assembled plan>"},
            "result_summary": _summarise_tool_result("verify_plan", verification),
            "verification": verification,
            "auto": True,
        })
        trace["verification"] = {
            "pass": bool(verification.get("pass")),
            "errors": verification.get("errors", []),
            "warnings": verification.get("warnings", []),
        }
        last_verified = {
            "canon": _canonical_plan(assembled),
            "pass": bool(verification.get("pass")),
            "errors": verification.get("errors", []),
        }

        if last_verified["pass"]:
            final_plan = assembled
            break
        if repairs >= MAX_REPAIRS:
            # Last-resort deterministic plan: the dossier envelope is already
            # budget-, eligibility- and cap-safe. Evidence fields stay as
            # assembled from the model / dossier.
            fallback = copy.deepcopy(assembled)
            envelope = dossier.get("reference_allocation_envelope", {})
            fallback["allocations"] = [
                {
                    "ad_variant_id": a["ad_variant_id"],
                    "scope": {"scope_id": a["scope"]["scope_id"]},
                    "allocation_usd": a["allocation_usd"],
                }
                for a in envelope.get("allocations", [])
            ]
            allocated = round(sum(a["allocation_usd"] for a in fallback["allocations"]), 2)
            fallback["unallocated_budget_usd"] = round(
                float(dossier["brief"].get("budget_usd") or 0) - allocated, 2
            )
            final_verification = await _execute_tool(
                "verify_plan",
                {"case_id": case_id, "plan_json": json.dumps(fallback, ensure_ascii=False)},
            )
            trace["tool_calls"].append({
                "turn": turn,
                "name": "verify_plan",
                "args": {"case_id": case_id, "plan_json": "<deterministic fallback envelope>"},
                "result_summary": _summarise_tool_result("verify_plan", final_verification),
                "verification": final_verification,
                "auto": True,
                "fallback": True,
            })
            trace["verification"] = {
                "pass": bool(final_verification.get("pass")),
                "errors": final_verification.get("errors", []),
                "warnings": final_verification.get("warnings", []),
            }
            trace["assembly"]["fallback_used"] = True
            final_plan = fallback
            break
        repairs += 1
        contents.append(types.Content(role="user", parts=[types.Part(
            text=(
                "The local verifier rejected the assembled plan:\n"
                + json.dumps(verification.get("errors", []), indent=1)
                + "\nFix every error and return the corrected full plan JSON. "
                "The decision_metrics values must match the dossier exactly."
            )
        )]))
        continue

    elapsed = round(time.monotonic() - started, 2)

    if final_plan is None:
        # Never observed a passing plan; reuse the last parsed plan if any.
        for turn_record in reversed(trace["turns"]):
            candidate = _parse_plan_text(turn_record.get("text", ""))
            if isinstance(candidate, dict):
                final_plan, assembly_info = _assemble_plan(candidate, dossier)
                trace["assembly"] = assembly_info
                break

    trace["elapsed_seconds"] = elapsed
    trace["finished_at"] = datetime.now(timezone.utc).isoformat()
    trace["tool_names"] = [c["name"] for c in trace["tool_calls"]]
    trace["auto_verifications"] = auto_verify_count
    trace["final_plan"] = final_plan
    trace["status"] = "completed" if final_plan else "failed"

    _write_trace(case_id, trace)
    if final_plan is None:
        raise RuntimeError(f"Agent did not produce a plan for {case_id}")
    return final_plan


# ---------------------------------------------------------------------------
# CLI (single case)
# ---------------------------------------------------------------------------

async def _main() -> None:
    parser = argparse.ArgumentParser(description="Run the planning agent for one case")
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    plan = await run_agent(args.case_id, resume=args.resume)
    print(json.dumps(plan, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(_main())
