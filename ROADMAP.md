# Equi-Metrics — Roadmap: LLM Layer Around the Ranking Model

> **For Claude Code:** This is a multi-phase backlog, not a task-by-task plan.
> Work **one phase at a time**, in order. For each phase:
> 1. Brainstorm, then write a short design spec in `docs/specs/YYYY-MM-DD-<topic>-design.md`.
> 2. Write an implementation plan in `docs/plans/YYYY-MM-DD-<topic>.md` with Goal / Architecture / Tech Stack / Global Constraints / File Structure / checkbox tasks.
> 3. Implement test-first on a branch, keep CI green (`.github/workflows/ci.yml`: backend `pytest`, frontend lint + vitest + build), then merge to `main`.
> 4. Tick this phase's boxes, record measured numbers in `TAKEAWAYS.md`, and update the README if user-facing behavior changed.
>
> Ask Ken before starting a new phase.

**Created:** 2026-12-03
**Why:** Equi-Metrics shows strong tabular ML (XGBRanker, notebook top-1 accuracy 64.8%, GroupKFold CV, published at FTC 2026) but no LLM work. The target role (Lockheed Martin AI Engineer) centers on LLM agents, tool use, structured output, evals, and *checking AI output against real data before it is used*. This roadmap adds an LLM layer **around** the model. It doesn't replace the model.

**Core principle:** XGBRanker does the predicting. The LLM explains, answers questions, and calls the model as a tool. Every number the LLM states must be checked against the data before a user sees it.

---

## Global Constraints (apply to every phase)

- **The model stays the source of truth.** The LLM never produces a ranking that gets shown as the model's prediction. Predictions come only from `app/ml/registry.py`.
- **Purely additive.** Existing endpoints (`/simulations/custom-run`, `/history`, `/stats`, etc.) and their tests stay unchanged. New features sit behind new routes and an `LLM_ENABLED` setting (off by default) in `app/config.py`.
- **No outcome leakage.** Anything sent to an LLM must exclude result columns: `runner_position`, `winner`, and any post-race field. Add a test that asserts this on the race-card serializer.
- **CI never calls a real LLM.** Use a fake LLM client in `backend/tests/fakes.py`, alongside the existing fake Mongo collections. Live-LLM evals run on demand from `backend/scripts/`.
- **Pinned dependencies** with a short comment explaining why, matching the style of `requirements.txt`.
- **Two LLM backends behind one interface:**
  - Local Ollama (Qwen) for development and evals, at $0
  - A hosted model (Claude via Amazon Bedrock or the Claude API) for production, because Render can't reach a local Ollama instance. Hard monthly spend cap, and paid-tier users only.
- **Human-only actions:** Render and Vercel deploys, Stripe config, creating or entering API keys or AWS credentials. Claude Code hands these back to Ken with exact steps.
- **Measure before and after**, and write every number into `TAKEAWAYS.md`.

---

## Phase 0 — Foundations (one evening)

- [x] `backend/scripts/eval_ranker.py`: compute XGBRanker **Top-1 accuracy and NDCG@3** over the historical races in `app/ml/data/test_races.csv` (group by `race_key`, score with the registry's `_score_and_rank` path). Only count races with exactly one winner, as in the notebook. This is the baseline every later phase compares against.
- [x] Add a **favorite baseline**: pick the runner with the lowest `runner_sp_dec` and report its Top-1. Any LLM result has to be read against this.
- [x] `backend/app/llm/` package:
  - `client.py`: an `LLMClient` protocol with `OllamaClient` and `BedrockClient` (or `AnthropicClient`) implementations, plus timeout, one retry, and a circuit breaker
  - `race_card.py`: serialize one race (from `race_key` or a custom field) into a compact text card with an explicit column allowlist and the leakage test above
- [x] Unit tests for the serializer and for client retry and timeout behavior, using the fake client.

**Done when:** baseline Top-1 / NDCG@3 for XGBRanker and the favorite are recorded in `TAKEAWAYS.md`.

**Status (2026-12-05):** done on branch `phase-0-foundations`. Numbers are in `TAKEAWAYS.md`. Finding: `runner_rpr` / `runner_tsr` look like post-race ratings (leakage); they are forbidden on the race card. Phase 1 needs a decision on how to handle this before comparing against XGBRanker.

---

## Phase 1 — Benchmark: LLM ranking vs. XGBRanker (one weekend)

**Goal:** Measure whether an LLM ranking horses straight from race cards can compete with the trained model. The likely answer is no, and showing that with evidence is the point.

**Posting lines covered:** structured output and validation · repeated evaluations and model/prompt comparisons · reporting what the results show.

Tasks:
- [x] Prompt the LLM with a race card and ask for a **JSON ranking**, validated by a Pydantic model (e.g. `LLMRanking { order: list[str] }`).
- [x] Validator: `order` must be an exact permutation of the race's runners, with no missing, duplicate or invented horses. On failure, retry once with the error message. Count the invalid-output rate as a metric.
- [x] `backend/scripts/eval_llm_ranker.py`: a fixed random sample of ~300 races (seeded), N=3 runs per configuration, reporting Top-1, NDCG@3, invalid-output rate, latency and cost.
- [x] Configurations to compare:
  - XGBRanker (from Phase 0)
  - favorite baseline
  - LLM zero-shot
  - LLM with 3 example races in the prompt (from the training-era data, never the eval sample)
  - LLM with **anonymized horse names** ("Horse A, B, C…"), to check whether it recognizes famous horses and races from its training data
- [x] Results table and a short written conclusion in `TAKEAWAYS.md`.

**Status (2026-12-06):** done. Full run finished (300 races x 3 runs x 3 configs). The LLM scored 15–16% top-1, at the 14.7% random-guess line and well below the 38.5% favorite baseline. Few-shot and anonymized names made no difference. Under 1% invalid output. Table and conclusion are in `TAKEAWAYS.md`.

**Done when:** the comparison table exists with mean ± std across runs, and the conclusion states what the numbers show.

---

## Phase 2 — Race analyst agent with model-as-tool (one or two weekends)

> **Note (Phase 0 finding):** `runner_rpr` / `runner_tsr` look post-race and are forbidden on the race card. Pick a different example field than `runner_rpr`.

**Goal:** An agent that answers race questions by calling the real model and the data as tools, and returns structured output.

**Posting lines covered:** tool use · chaining model calls and tools into multi-step agent workflows · retries, fallbacks and error handling · structured output.

Tasks:
- [x] Tools in `backend/app/llm/tools.py`, thin wrappers over existing registry functions, with validated arguments:
  - `predict_field(context, profile_ids)` → `registry.predict_custom`
  - `get_race_card(race_key)`
  - `horse_profile(name)` → reuse `registry.search_horses`
  - `jockey_trainer_stats(name, surface?, distance_category?)`, a simple aggregate over `test_races.csv`
- [x] Agent loop in `backend/app/llm/agent.py`. Either hand-roll it (mirroring PikaRAG's `/analyze`) or use LangGraph if PikaRAG's Phase 5 went that way. Max steps, one retry per failed tool call, and a fallback answer if the loop runs out.
- [x] Output schema, e.g. `RacePreview { picks: [{ horse, model_rank, reasons: [{ claim, field, value }] }], summary }`. Each reason names the **data field** it relies on (e.g. `horse_elo_before`, `jockey_win_rate`; RPR/TSR are banned).
- [x] Tests with a scripted fake LLM covering a correct tool sequence, a bad tool argument, a tool error, hitting the step limit, and malformed final JSON.

**Done when:** the agent produces a valid `RacePreview` for any field the custom race builder can create, and all agent tests run in CI with the fake client.

**Status (2026-12-06):** done on branch `phase-2-race-agent`. Live eval on 30 custom fields with local qwen: 100% valid previews, 0 fallbacks, 179/180 cited values correct, but only 13/28 "highest/best" claims true, and the agent only ever called `predict_field`. Phase 3 has to check claims (comparisons within the field), not just values. Details in `TAKEAWAYS.md`.

---

## Phase 3 — Fact-checking validator (one weekend)

> **Note (Phase 0 finding):** `runner_rpr` / `runner_tsr` look post-race and are forbidden on the race card. Pick a different example field than `runner_rpr`.

**Goal:** Reject any preview claim that doesn't match the data. This mirrors the posting's "check AI output against real data and metadata before it is used."

Tasks:
- [x] `backend/app/llm/validate.py` runs these checks on every `RacePreview`:
  - every `horse` is in the field
  - every `model_rank` matches the registry's actual output for that field
  - every `field` is a real column in the allowlist (no invented stats)
  - every `value` matches the data for that horse, with a small tolerance for rounded numbers
- [x] When a preview fails, send the specific failures back to the LLM for one retry. If it still fails, drop the failing reasons and mark the preview "partially verified", or return only the model ranking with no LLM text.
- [x] Eval script `backend/scripts/eval_previews.py` on ~50 races, reporting:
  - claims generated
  - claims rejected
  - retry success rate
  - the **unsupported-claim rate before and after validation**
- [x] Planted-error tests: hand-written previews with a wrong Elo, an invented horse, a wrong rank and an invented column, each of which must be caught.

**Done when:** the before and after unsupported-claim rates are in `TAKEAWAYS.md`, and the planted-error tests run in CI.

**Status (2026-12-06):** done on branch `phase-3-validator`. 50 custom fields with local qwen and mixed questions: unsupported claims 15.6% of first answers → 0% of shown claims, and a hand audit found 40/40 sampled shown claims true. 86% verified, 8% partial, 6% fallback. Comparisons are declared and checked (agreed scope change from values-only). Most rejected claims were true but uncheckable as written; extra numbers inside a claim and free-text summaries are not verified yet. Details in `TAKEAWAYS.md`.

---

## Phase 4 — Ship it in the app (one weekend)

- [x] `POST /simulations/preview` (or attach a preview to a `custom-run` result), restricted to `tier == "paid"`, rate-limited with the existing `slowapi` setup, and only active when `LLM_ENABLED` is on.
- [ ] Production uses the hosted client with the spend cap. Log tokens and cost per request. *(Logging done. Hosted client and spend cap deferred: Ken chose $0, local Ollama only.)*
- [x] Frontend: a "Race preview" panel on the simulation result page. Each reason shows the data value it's based on, e.g. "Elo 1,642, 2nd in field". Partially verified previews are labeled as such. Add vitest coverage in the same style as the existing page tests.
- [x] Backend tests: auth and tier gating, a disabled flag, a fake-LLM happy path, and the validator rejecting a bad preview.

**Human-only:** Ken adds the hosted-LLM key to Render, sets the spend cap, and deploys.

**Done when:** paid users see verified previews on the live site.

**Status (2026-12-06):** done locally on branch `phase-4-race-preview`, with the "done when" changed by agreement. Ken chose $0, so previews run on local Ollama and `LLM_ENABLED` stays off in production (Render can't reach a local model). They work end to end locally for paid users: the feature flag, tier gating, rate and concurrency limits, verified reasons with data labels and the "partially verified" label are all in place. Going live later needs a hosted backend, the spend cap and per-user rate limits. Details in `TAKEAWAYS.md`.

---

## Phase 5 (optional) — Text-to-SQL "ask the data" (one weekend)

- [x] Load `test_races.csv` into DuckDB, a local file database that needs no server.
- [x] LLM writes SQL from a question, e.g. "which trainers win most in Class 1 turf sprints?"
- [x] **Schema check before running anything:** parse the SQL with `sqlglot`, extract every table and column, and confirm each exists in DuckDB's `information_schema`. Allow only read queries (`SELECT`). Retry once with the error message, then refuse.
- [x] Eval set of ~30 questions with hand-written reference SQL, reporting execution accuracy, invalid-SQL-caught rate and refusal rate.

**Done when:** those metrics are in `TAKEAWAYS.md`.

**Status (2026-12-06):** done on branch `phase-5-text-to-sql`, offline only (CLI + eval; duckdb/sqlglot are dev dependencies). 38 questions × 3 runs with local qwen: 76.7% execution accuracy, 83.3% correct refusals, 1.1% false refusals, 33/33 planted invalid queries caught. The model mostly fails by counting runner rows as races. Found along the way: `race_key` merges races from different courses (affects earlier phases). Details in `TAKEAWAYS.md`.

---

## Resume bullets to fill in as phases ship

Replace X/Y/Z with measured numbers from `TAKEAWAYS.md`.

- **Phase 1:** Benchmarked direct LLM ranking against the trained XGBRanker on ~300 held-out races (3 runs each, with schema-validated JSON output); the LLM reached ~15% top-1 (random-guess level) vs. 38.5% for the market favorite, and a name-anonymization test checked whether it was recognizing famous races.
- **Phases 2 + 3:** Built a race analyst agent that calls the XGBRanker and race data as tools, and fact-checks every generated claim (values and comparisons) against the dataset, cutting unsupported claims from 15.6% of generated claims to 0% of shown claims on a 50-race eval (40/40 hand-audited shown claims true).
- **Phase 4:** Built fact-checked race previews for paid users (feature flag, tier gating, rate, concurrency and time limits), running on a local model at $0 and kept off in production until a hosted backend is funded.
- **Phase 5:** Built a text-to-SQL agent over DuckDB that checks every query against the live schema and allows only single read-only statements before anything runs (33/33 planted invalid or unsafe queries caught); on a 38-question eval it reached 76.7% execution accuracy and 83% correct refusals with a local 9B model.
