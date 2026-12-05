# Phase 1 — LLM Ranking Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Build and run a resumable benchmark of LLM race ranking vs. XGBRanker and the market favorite.

**Architecture:** Client gets temperature/seed. A new `app/llm/ranking.py` parses and validates JSON rankings with one error-feedback retry. `scripts/eval_llm_ranker.py` samples races, runs three prompt configurations x N seeded runs, appends results to JSONL, and aggregates a report.

**Tech Stack:** Python 3.13, pydantic, pandas, Phase 0's `LLMClient`/`ResilientClient`/`race_card`/`ranking_metrics`, local Ollama `qwen3.5:9b`.

**Spec:** `docs/specs/2026-12-05-phase1-llm-benchmark-design.md`

## Global Constraints

- Work from `backend/` with `.venv/bin/python`. Baseline before this plan: **135 tests pass**. Existing tests stay green and unchanged.
- Branch `phase-1-llm-benchmark`; commit locally, **no Co-Authored-By trailer**; do not push or merge.
- CI never calls a real LLM; tests use `FakeLLMClient` and hand-made rows.
- No RPR/TSR (or any forbidden column) in prompts: examples and cards go through `build_race_card`. Few-shot *answers* use `runner_position` of the example races only.
- Defaults of existing clients are unchanged (temperature 0.0, no seed).
- Nothing in `app/main.py` or any router imports the new code.
- Human-only: starting the multi-hour run if the laptop must stay awake; any Bedrock run.

## File Structure

- Modify `backend/app/llm/client.py` — `temperature`, `seed`.
- Create `backend/app/llm/ranking.py` — parsing, validation, `rank_race`, prompt builders.
- Create `backend/scripts/eval_llm_ranker.py` — sampling, runner, resume, aggregation, CLI (`run`, `report`).
- Tests: `tests/test_llm_ollama.py` and `tests/test_llm_bedrock.py` (extend), `tests/test_llm_ranking.py`, `tests/test_eval_llm_ranker.py`.
- Modify `TAKEAWAYS.md`, `ROADMAP.md`.

---

### Task 1: Temperature and seed on the clients

**Interfaces:**
- Produces: `OllamaClient(model, base_url, timeout, transport, temperature: float = 0.0, seed: int | None = None)`; `BedrockClient(model_id, region, timeout, client, temperature: float = 0.0)`.

- [ ] Write failing tests: in `test_llm_ollama.py`, a client built with `temperature=0.7, seed=3` sends `body["options"] == {"temperature": 0.7, "seed": 3}`; default client sends `{"temperature": 0}` with no `seed` key. In `test_llm_bedrock.py`, `temperature=0.7` yields `inferenceConfig["temperature"] == 0.7`.
- [ ] Run, confirm they fail.
- [ ] Implement: store `self._temperature`/`self._seed`, build `options = {"temperature": self._temperature}` plus `seed` only when not None; Bedrock uses `self._temperature`.
- [ ] Run the full suite (must stay green), commit `Add temperature and seed to LLM clients`.

### Task 2: Ranking parse, validation, and `rank_race`

**Interfaces:**
- Produces in `app/llm/ranking.py`:
  - `LLMRanking(order: list[str])`
  - `parse_ranking(text: str) -> LLMRanking` (raises `ValueError`)
  - `check_permutation(order: list[str], runners: list[str]) -> list[str]`
  - `RankResult` frozen dataclass: `order: list[str] | None`, `valid: bool`, `retried: bool`, `input_tokens: int`, `output_tokens: int`, `latency_s: float`, `error: str | None`
  - `rank_race(client, system: str, user: str, runners: list[str]) -> RankResult`
  - `SYSTEM_PROMPT: str`, `zero_shot_prompt(card_text: str) -> str`, `few_shot_prompt(card_text: str, examples: list[tuple[str, list[str]]]) -> str`

- [ ] Write failing tests in `tests/test_llm_ranking.py`:
  - `parse_ranking`: `'{"order": ["A","B"]}'`; the same inside ```` ```json ```` fences; with a sentence before and after; invalid JSON raises `ValueError`; `{"order": "A"}` and `{"rank": []}` raise `ValueError`.
  - `check_permutation(["A","B"], ["A","B"]) == []`; missing, duplicate and invented each produce a message naming the offending horse; `"a"` is not `"A"` (exact match).
  - `rank_race` with `FakeLLMClient`: valid first try -> `valid=True, retried=False`; invalid then valid -> `retried=True`, second call's user prompt contains the error text and the original prompt, tokens/latency are summed (use `LLMResponse` items with known tokens); invalid twice -> `valid=False, order=None, error` set, exactly 2 calls; `TransientLLMError` and `CircuitOpenError` raised by the fake propagate.
  - `zero_shot_prompt` contains the card text; `few_shot_prompt` contains each example's card and its order as JSON, before the target card.
- [ ] Run, confirm failure.
- [ ] Implement. `parse_ranking`: strip code fences, locate the first balanced `{...}` object, `json.loads`, validate with `LLMRanking`; any failure becomes `ValueError("...")`. `rank_race`: call once; if parse or permutation fails, call again with `user + "\n\nYour previous answer was invalid: <errors>. Reply again with JSON only."`; sum tokens/latency. `SYSTEM_PROMPT`: ranks the runners best to worst by likelihood of winning, uses only the card, replies with JSON `{"order": [...]}` containing every runner exactly once using the exact names given.
- [ ] Run; commit `Add LLM ranking parser, validator, and rank_race`.

### Task 3: Eval helpers (sampling, anonymization, resume, aggregation)

**Interfaces:**
- Produces in `scripts/eval_llm_ranker.py`:
  - `pick_example_races(races, n=3) -> list` (first `n` single-winner races by `race_key` order that have at least 5 runners)
  - `sample_races(races, example_keys, n, seed) -> list` (seeded, deterministic, excludes example keys)
  - `true_order(race_df) -> list[str]` (by numeric `runner_position`, NaN last, ties by row order)
  - `done_keys(path) -> set[tuple[str, int, str]]` over JSONL rows `(config, run, race_key)`
  - `aggregate(rows, configs) -> dict` per config: `runs` (list of per-run `{top1, ndcg3}`), `top1_mean/std`, `ndcg3_mean/std`, `invalid_rate`, `retry_rate`, `latency_mean`, `tokens_in`, `tokens_out`

- [ ] Write failing tests in `tests/test_eval_llm_ranker.py` with small hand-made frames and rows: sampling is deterministic for a seed, differs for another seed, excludes example keys and dead heats; `true_order` handles NaN and ties; `done_keys` reads a temp JSONL (and returns empty for a missing file); `aggregate` on hand-made rows gives the expected mean, population std across runs, invalid rate (invalid rows count as top1 0), and retry rate.
- [ ] Run, confirm failure.
- [ ] Implement the helpers (std via `statistics.pstdev`; with one run std is 0.0).
- [ ] Run; commit `Add LLM eval sampling and aggregation helpers`.

### Task 4: Runner, report, and CLI

**Interfaces:**
- Consumes: Tasks 1-3, `rank_race`, `build_race_card(..., anonymize=)`, `OllamaClient`, `ResilientClient`, `rank_by_column`, `evaluate`, `mask_ratings`.
- Produces: `python -m scripts.eval_llm_ranker run [--races 300] [--runs 3] [--seed 42] [--model qwen3.5:9b] [--configs zero_shot few_shot anonymized] [--out PATH] [--temperature 0.7]` and `python -m scripts.eval_llm_ranker report [--out PATH] [--races ...]`.

- [ ] Write failing tests: `run_config_race(...)` with `FakeLLMClient` writes one JSONL row with keys `config, run, race_key, valid, retried, top1, ndcg3, input_tokens, output_tokens, latency_s`; anonymized scoring maps `Horse X` labels back to names (fake answers with labels, assert `top1` computed on real names); re-running skips done keys (call count unchanged); `CircuitOpenError` from the fake stops the loop and exits with the already-written rows intact.
- [ ] Run, confirm failure.
- [ ] Implement. `run`: load `test_races.csv`, `single_winner_races`, choose examples, sample, then loop run -> config -> race; build a fresh `ResilientClient(OllamaClient(model, temperature=T, seed=run))` per run; write each row with `flush`; print progress with ETA every 10 rows; on `TransientLLMError` after retries record the row as invalid with the error; on `CircuitOpenError` print a clear message and exit 1. `report`: aggregate LLM rows; compute baselines on the same sampled races (favorite via `rank_by_column`, XGBRanker as-is, XGBRanker masked); print one table with the labels from the spec ("uses post-race RPR/TSR - not a fair opponent", "approximate").
- [ ] Run the full suite; commit `Add LLM ranking eval runner and report`.

### Task 5: Pilot, long-run handoff, docs

- [ ] Pilot: `.venv/bin/python -m scripts.eval_llm_ranker run --races 5 --runs 1 --out /tmp-free scratch path` (use the session scratchpad directory, not the repo). Expected: 15 rows, no crashes, valid JSON rate reported. Then `report` on it. Record the pilot's invalid rate and per-call latency, and stop and report if the invalid rate is above 30% (prompt problem).
- [ ] Re-run the same command to confirm resume skips everything.
- [ ] Update `ROADMAP.md`: tick Phase 1 tasks that are built; leave "Results table and conclusion" unticked until the full run finishes. Update spec if behavior diverged.
- [ ] Commit docs. Hand Ken the exact full-run command (`.venv/bin/python -m scripts.eval_llm_ranker run --out results/phase1.jsonl`), the resume note, and the `report` command. The full run itself is Ken's to start (multi-hour, laptop must stay awake).
