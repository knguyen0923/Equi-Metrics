# Phase 1 — LLM Ranking Benchmark: Design

**Date:** 2026-12-05
**Roadmap:** `ROADMAP.md`, Phase 1
**Depends on:** Phase 0 (merged): `app/llm/client.py`, `app/llm/race_card.py`, `scripts/ranking_metrics.py`

## Goal

Measure whether an LLM ranking horses from race cards alone can compete with XGBRanker, using schema-validated JSON output and repeated runs. The likely result is that it cannot; the point is to show it with numbers.

## Decisions (agreed with Ken)

- **Fairness rules** (because of the RPR/TSR leak found in Phase 0, no retraining):
  - The LLM card never contains RPR/TSR (already enforced by `race_card.py`).
  - The benchmark is read against the **market favorite (38.9% Top-1)** and the **masked XGBRanker (~31.8%, approximate)**.
  - XGBRanker as-is (76.5%) stays in the table but is labeled "uses post-race RPR/TSR — not a fair opponent".
- **Scale:** full 300 races x 3 runs x 3 LLM configurations, local Ollama (`qwen3.5:9b`, ~10 s/call, so roughly 8-12 hours). The script is resumable; `--races` scales it down.
- **Results are written into `TAKEAWAYS.md` by hand** after the run.

## Components

### 1. Client changes (`app/llm/client.py`)

`OllamaClient` and `BedrockClient` gain a constructor `temperature: float = 0.0`; `OllamaClient` also gains `seed: int | None = None` (sent in Ollama `options`). Defaults keep Phase 0 behavior unchanged. Repeated runs use temperature 0.7 with seeds 0, 1, 2 so runs differ but are reproducible.

### 2. Ranking module (`app/llm/ranking.py`)

- `LLMRanking(BaseModel)`: `order: list[str]`.
- `parse_ranking(text) -> LLMRanking`: tolerates markdown fences and leading/trailing prose by extracting the first JSON object; raises `ValueError` with a readable message otherwise.
- `check_permutation(order, runners) -> list[str]`: errors for missing, duplicate and invented names (empty list means valid).
- `rank_race(client, system, user, runners) -> RankResult`: calls the client, parses, validates; on failure retries **once** with the error message appended to the prompt. `RankResult(order | None, valid, retried, input_tokens, output_tokens, latency_s, error)`. Tokens and latency are summed over both attempts. A `TransientLLMError` after the client's own retries propagates as a recorded error row; `CircuitOpenError` aborts the run.
- Prompt builders: `zero_shot_prompt(card)`, `few_shot_prompt(card, examples)`. Examples are `(card_text, true_order)` pairs.

### 3. Eval script (`scripts/eval_llm_ranker.py`)

- Seeded random sample (seed 42) of single-winner races, excluding 3 fixed few-shot example races. Examples come from `test_races.csv` but are held out of the sampling pool, so they are never in the eval sample (a small deviation from "training-era data": the training split isn't shipped in the repo).
- Configurations: `zero_shot`, `few_shot` (3 worked examples with true finishing orders), `anonymized` (horse names replaced by `Horse A, B, ...`; scoring maps labels back). Anonymization hides horse names only; jockey, trainer, course and date remain visible, which is a stated limitation of the memorization test.
- Each (config, run, race) result is appended to a JSONL file; re-running skips finished keys, so it can be interrupted and resumed.
- Invalid output (after the single retry) counts as a miss (Top-1 = 0, NDCG@3 = 0) and is also reported as an invalid-output rate.
- Report: per configuration, per-run Top-1 and NDCG@3, then mean +/- std across runs, invalid-output rate, retry rate, mean latency, total tokens, cost ($0 locally). Baselines on the same sample: favorite, XGBRanker as-is (labeled), XGBRanker masked (labeled approximate). The `report` subcommand re-aggregates from the JSONL without calling the model.

## Testing

Test-first, no real LLM in CI:

- Parser: clean JSON, fenced JSON, prose around JSON, invalid JSON, wrong shape.
- Permutation check: missing, duplicate, invented, case/whitespace exactness, valid.
- `rank_race` with `FakeLLMClient`: valid first try; invalid then valid (retry prompt contains the error; tokens summed); invalid twice (valid False, order None); transient error propagates; circuit-open propagates.
- Client: temperature and seed reach the request body (Ollama) and `inferenceConfig` (Bedrock); defaults unchanged.
- Eval helpers: sampling is deterministic, excludes example races and dead heats; anonymization round-trip; resume skips done keys; aggregation math (mean, std, invalid rate) on hand-made rows.

## Out of scope

Retraining, a no-leak model, any route or UI, hosted-model runs (Bedrock needs credentials), prompt tuning beyond the three fixed prompts.

## Done when

The comparison table with mean +/- std across 3 runs is in `TAKEAWAYS.md` with a conclusion stating what the numbers show, using the fairness rules above.

## Changes found while piloting (2026-12-05)

- **Country suffix:** the card listed `Monty Beau (GB)`; the model dropped the suffix and strict validation rejected 80% of first zero-shot answers. `build_race_card(strip_country_suffix=True)` now shows short names (falling back to full names if two collide) and maps back for scoring. First-try invalid rate went from 80% to 0% on the pilot.
- **Context window:** Ollama defaults to 4,096 tokens and silently truncated the ~7.8k-token few-shot prompt, producing 1-2k-token ramblings (50-170 s/call). The eval now sets `num_ctx=16384` and `num_predict=512`; few-shot calls are ~45 s and valid first try.
- **Timing:** about 10 s (zero-shot), 4 s (anonymized), 45 s (few-shot) per call, so the full run is roughly 15 hours, not the 8-12 first estimated. `--races` scales it down.
