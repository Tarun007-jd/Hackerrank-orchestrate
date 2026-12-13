# Orchestrate Marketing Campaign Analyzer

## Overview

This submission runs a Gemini function-calling agent over the scored marketing
requests, retrieves cutoff-aware evidence from the provided SQLite databases and
creative assets, and writes one plan per case to `output.csv`.

The final scored run uses `gemini-3.5-flash-lite` for creative indexing, the
planning agent and the batched evaluator judge.

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure environment variables

Create a local `.env` at the repository root (preferred) or in `code/`. The file
is gitignored and must never be committed or included in `code.zip`.

```bash
cp code/.env.example .env
# Then edit .env and add your GEMINI_API_KEY
```

Supported settings:

| Variable | Final value | Meaning |
| --- | --- | --- |
| `GEMINI_API_KEY` | local secret | Google AI Studio API key |
| `CREATIVE_MODEL` | `gemini-3.5-flash-lite` | multimodal creative indexer |
| `AGENT_MODEL` | `gemini-3.5-flash-lite` | planning agent |
| `EVAL_MODEL` | `gemini-3.5-flash-lite` | batched LLM judge |
| `CONCURRENCY` | `3` | concurrent cases |
| `RPM_LIMIT` | `14` | shared requests-per-minute pace |

The client loads the repository-root `.env` first and falls back to
`code/.env`. `llm_client.py` also has safe defaults matching the table above.

### 3. Build the multimodal creative index

```bash
python code/creative_indexer.py
```

This reads every unique media path in `dataset/ads.sqlite`, resolves the file in
`dataset/media/`, and caches a structured description in
`code/cache/creative_index.json`. The run is resumable: cached assets are
reused, missing assets are indexed, and the index is checkpointed after every
asset. `max_output_tokens=1400` caps each multimodal call.

## Usage

### Single-command reproduction

From the repository root, with the defaults above, the two commands reproduce
the submission run and the reports:

```bash
python code/main.py
python code/evaluation/main.py
```

### Run the scored agent

```bash
python code/main.py \
  --input dataset/marketing_requests.csv \
  --output output.csv \
  --resume
```

| Argument | Default | Description |
| --- | --- | --- |
| `--input` | `dataset/marketing_requests.csv` | requests CSV |
| `--output` | `output.csv` | output CSV at the repository root |
| `--limit` | `None` | run only the first N cases |
| `--resume` | `False` | reuse completed traces / rows and skip finished cases |

The runner prints progress every 25 completed cases. A transient API or parse
error is retried with exponential backoff inside the case; after the first pass,
one automatic resume-style pass retries every remaining case. A case trace is
deleted when its plan fails output validation so the retry cannot reuse a bad
plan.

### Run the evaluator

```bash
python code/evaluation/main.py \
  --input dataset/marketing_requests.csv \
  --output output.csv
```

This writes:

- `code/evaluation/evaluation.md` - one verdict per scored `case_id` across
  Evidence, Reasoning and Decision, plus a file-level UTF-8/LF/JSON audit.
- `code/evaluation/usage_report.md` - per-stage and per-model call counts,
  input/output/thought tokens, totals, per-request averages over 500 requests,
  and estimated USD cost for the final run.

The deterministic checks run on all 500 cases individually. Each case is
reviewed on the three dimensions:

- **Evidence** - the trace shows the `get_case_dossier`,
  `inspect_creatives` and `verify_plan` tool calls, the trace status is
  `completed`, a `verify_plan` verdict is recorded, and `evidence_refs_json`
  cites real dossier record ids with a note on what each supports.
- **Reasoning** - reported primary/secondary values, statuses, operators,
  limits and `meets_limit` match the dossier `reference_decision_metrics`;
  video creative advice carries an `MM:SS-MM:SS` window; analyzed comparisons
  name recorded arms and a finding; proposed tests state a decision rule.
- **Decision** - the deterministic verifier checks the header, case
  coverage, budget math, eligible campaign-only placements, spend and
  capacity caps, the secondary metric limit, metric fidelity, comparison
  shape and evidence ids.

The LLM judge batches twenty cases per call, so 500 cases use 25 judge calls.
`--no-judge` disables the judge.

## Agent design

### Two-call clean path

1. The initial user message supplies the `case_id`, `as_of`, budget, objective,
   secondary limit and the full candidate ad id list.
2. Turn 1: Gemini calls `get_case_dossier(case_id)` and
   `inspect_creatives(ad_ids, as_of)` together in the same response.
3. Turn 2: Gemini returns the complete plan as JSON in JSON mode.
4. The harness runs the deterministic `verify_plan` immediately. When it
   passes, the trace records the `verify_plan` entry and the loop stops without
   another model turn. Only a rejected plan triggers a repair turn.

Clean cases therefore use two model calls. The trace stores every turn, tool
call, token count, assembly note and verification verdict in
`code/traces/<case_id>.json`.

### Tools

- `get_case_dossier(case_id)` returns a strict, cutoff-aware bundle:
  request/campaign brief, eligible and ineligible scopes, a compact delivery
  index (every `delivery_id`, outcome report id and secondary report id), pooled
  `ad_scope_metrics`, exact `reference_decision_metrics`, spend/capacity limits,
  A/B comparisons, video segments and peer benchmarks.
- `inspect_creatives(ad_ids, as_of)` returns cached multimodal analysis:
  headline, on-screen text, spoken audio, visual scenes with `MM:SS` timestamps,
  offers/claims, ad copy, CTA and cutoff-filtered video engagement windows.
- `verify_plan(case_id, plan_json)` checks the contract, eligibility, budget
  math, spend/capacity caps, secondary-limit compliance, metric fidelity,
  comparison shape and evidence ids. It is called automatically by the harness.

### Deterministic plan assembly

The dossier precomputes every eligible campaign ad/scope pair, its primary and
secondary metric, status, operator, limit and pass/fail. After the model
answers, the harness copies those factual `decision_metrics` values verbatim so
losing and pending placements are reported accurately. It also removes
unfundable or over-cap allocations, recomputes `unallocated_budget_usd`, and
falls back to the deterministic reference allocation envelope if the model's
allocations cannot be made valid.

Creative recommendations keep the model's evidence-backed advice. Video
references use the published `MM:SS-MM:SS` window; image or copy references use
the exact visible detail or line of copy. A fallback recommendation, evidence
list and rationale are generated from the dossier only when the model omits
them.

### Comparison handling

For a completed test, the plan reports `status: "analyzed"`, the recorded
`comparison_id`, arm ids, `varied`, `held_fixed`, and a finding with both arms'
primary and secondary results. Completed comparisons are cross-checked against
`ab_tests.sqlite`. When more evidence would change today's decision, a
`status: "proposed"` entry states the arms, what changes, what stays fixed and
the decision rule. When the request supplies test prices or a result deadline,
the proposed entry includes the cost and timing fields described in
`dataset/output_json.md`.

## Output contract

`output.csv` has exactly these eight columns, in order:

```text
case_id,allocations_json,unallocated_budget_usd,decision_metrics_json,creative_recommendations_json,comparisons_json,evidence_refs_json,rationale
```

Every `_json` cell is a compact single-line JSON array. The file is UTF-8 with
pure LF line endings. `code/verifier.py output.csv` checks the header, case
coverage, budget math, eligibility, campaign-only ads, caps, secondary limits,
metric fidelity, comparisons, evidence ids and JSON shapes.

## Token usage and cost

The token report uses the real `usage_metadata` returned by Gemini for every
call: creative indexing, agent turns (including repairs and retries) and the
batched evaluator judge. The final report divides totals by the 500 scored
requests and applies the December 2026 Gemini rates. The full per-model rate
table and per-model breakdown are in `code/evaluation/usage_report.md`.

## Nondeterminism and cost notes

- Gemini sampling makes wording and JSON ordering vary between runs. The
  deterministic dossier metrics, allocation caps and verifier checks keep the
  decision facts stable.
- Clean cases use two model calls; rejected plans use one repair turn. The
  trace records `auto_verifications` and the token count for every case.
- The creative index is cached, so re-running the agent does not re-pay for
  media analysis. Deleting `code/cache/creative_index.json` forces re-indexing
  and adds multimodal calls.
- `CONCURRENCY=3` with `RPM_LIMIT=14` is sized for the free tier. A paid tier can
  raise both values in `.env`.
- Multi-model failover: `AGENT_MODELS`, `CREATIVE_MODELS` and `EVAL_MODELS` in
  `.env` (or the built-in defaults) define the ordered candidate list. A model
  is skipped for the rest of the run after a daily/RPD 429, two 429 retries,
  or an unavailable (404/403) response, and the next model in the list is
  used immediately. The actual model used is recorded in
  `code/cache/usage_log.jsonl`.
- API keys, `.env` files and private configuration must stay out of `code.zip`.

## Files

```text
code/
  main.py                 runner and CSV contract
  agent.py                two-call Gemini tool loop + deterministic assembly
  tools.py                dossier, creative inspection, verify_plan
  creative_indexer.py     resumable multimodal index
  llm_client.py           Gemini client, token log, RPM pacing, retries
  verifier.py             deterministic output verifier
  evaluation/main.py      deterministic checks + batched LLM judge
  evaluation/evaluation.md
  evaluation/usage_report.md
  cache/creative_index.json
  cache/usage_log.jsonl
  traces/<case_id>.json   one trace per scored case
```

## Security

- `.env` is gitignored and excluded from the archive.
- No API key, bearer token or private credential is written to traces, reports
  or `code.zip`.
- If `GEMINI_API_KEY` is missing, the client raises a clear error only when a
  model call is attempted; the offline verifier and report generator still run.
