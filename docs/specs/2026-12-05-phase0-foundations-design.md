# Phase 0 — Foundations: Design

**Date:** 2026-12-05
**Roadmap:** `ROADMAP.md`, Phase 0
**Status:** Approved by Ken in chat (2026-12-05)

## Goal

Record baseline ranking accuracy for XGBRanker and for a favorite-pick baseline, and lay down the LLM plumbing (client interface, race-card serializer) that Phases 1–5 build on. Nothing user-facing changes.

## Decisions

- Hosted backend: **Amazon Bedrock** (Converse API via `boto3`). Local backend: **Ollama**, default model `qwen3.5:9b`.
- Circuit breaker is hand-rolled (small); no resilience library.
- Git: work on branch `phase-0-foundations`, commit locally with no Co-Authored-By trailer, Ken merges.
- Docs live in `docs/specs/` and `docs/plans/` (roadmap convention).

## Components

### 1. Metrics and baseline eval (`backend/scripts/`)

- `ranking_metrics.py` (importable): `top1(ranked, winner)` and `ndcg_at_k(ranked, relevance, k)` as pure functions, reused by Phase 1.
- `eval_ranker.py`:
  - Load `app/ml/data/test_races.csv`, group by `race_key`.
  - Keep only races with exactly one row where `winner == 1` (as in the notebook).
  - XGBRanker: score each race via `registry._score_and_rank`, take rank 1 as the pick.
  - Favorite baseline: runner with the lowest `runner_sp_dec`. Rows with `runner_sp_dec <= 0` (the "no price" sentinel) are ineligible; ties go to the first row. Races with no priced runner are excluded from the favorite figure and the excluded count is reported.
  - Report Top-1 and NDCG@3 for both, race count, and excluded counts, as a printed table.
  - NDCG@3 uses binary relevance (winner = 1), so it measures where the winner lands in the top 3.
- Also reports single-column rankings (highest RPR, TSR, official rating) and, with `--mask-ratings`, an approximate XGBRanker ablation that hides RPR/TSR. Added after a pre-implementation check showed RPR/TSR leak the result.
- The numbers are copied into `TAKEAWAYS.md` by hand after the first run.

### 2. LLM client (`backend/app/llm/client.py`)

- `LLMResponse(text, input_tokens, output_tokens, latency_s)` dataclass.
- `LLMClient` protocol: `complete(system: str, user: str) -> LLMResponse`.
- `OllamaClient(model, base_url, timeout)`: POST to `/api/chat` via `httpx`, `stream: false`.
- `BedrockClient(model_id, region, timeout)`: `boto3` `bedrock-runtime` `converse`. Token usage is read from the response `usage` block.
- `ResilientClient(inner, retries=1, breaker)`: wraps any `LLMClient`. Retries once on transient errors (timeouts, connection errors, 5xx/throttling), never on validation or 4xx errors. Circuit breaker opens after N consecutive failures and fails fast with `CircuitOpenError` until a cooldown elapses, then allows one trial call.
- `build_client(settings)` returns a `ResilientClient` for the configured backend.
- Settings added to `app/config.py`, all defaulting safe: `llm_enabled=False`, `llm_backend="ollama"`, `ollama_model="qwen3.5:9b"`, `ollama_base_url="http://localhost:11434"`, `bedrock_model_id=""`, `bedrock_region="us-east-1"`, `llm_timeout_seconds=60`.
- `boto3` pinned in `requirements.txt` with a comment. It is imported lazily inside `BedrockClient` so the app does not need AWS config to start.
- No route uses any of this yet.

### 3. Race-card serializer (`backend/app/llm/race_card.py`)

- `ALLOWED_COLUMNS`: explicit allowlist of race-context and pre-race runner columns (course, class, going, surface, distance, runner age/sex/weight/draw/headgear, OR/RPR/TSR, SP, jockey, trainer, Elo fields, pedigree fields, rank features).
- `FORBIDDEN_COLUMNS`: `runner_position`, `winner`, `runner_bsp` (Betfair price at the off), and `runner_rpr`, `runner_tsr`, `rpr_rank`, `tsr_rank`, `rpr_missing`, `tsr_missing`. RPR/TSR are forbidden because, as single features, they beat the market favorite by 15-20 points, which indicates they are post-race ratings for the same race (see `TAKEAWAYS.md`). `IGNORED_COLUMNS` holds IDs, derived/redundant columns and unclear-provenance aggregates. Allowed, forbidden and ignored must partition every CSV column (tested).
- `build_race_card(race_df, anonymize=False) -> RaceCard` returns the text plus a `horse_labels` mapping (anonymized label to real name), so Phase 1 can map LLM output back.
- Works on any race DataFrame (historical by `race_key`, or custom-built field).
- Rows are emitted in a stable, non-informative order (sorted by draw, then name) so row order cannot leak the result.

### 4. Fake client (`backend/tests/fakes.py`)

`FakeLLMClient(script)`: each call pops the next scripted item (an `LLMResponse`/string, or an exception to raise) and records `(system, user)` for assertions.

## Testing

All test-first, pytest, no network and no real LLM:

- Metrics: hand-made races with known Top-1 and NDCG@3 values, including ties and a winner outside the top 3.
- Baseline selection: no-price sentinel, tie-breaking, all-unpriced race.
- Serializer: leakage test (no forbidden column name or value appears in the card or allowlist), allowlist columns all exist in `test_races.csv`, anonymization round-trip, stable ordering.
- Client: Ollama request/response parsing with `httpx.MockTransport`; Bedrock with a stubbed boto3 client; retry-once, no retry on 4xx, timeout, breaker open/half-open/close using an injected clock.
- Config: new settings default to disabled.
- Existing tests must continue to pass unchanged.

## Out of scope

LLM prompts, any route, frontend, live Bedrock calls (needs AWS credentials, human-only), and the Phase 1 benchmark.

## Done when

XGBRanker and favorite Top-1 / NDCG@3 are recorded in `TAKEAWAYS.md`, the `app/llm/` package and tests are green in the existing CI commands, and the branch is ready for Ken to merge.
