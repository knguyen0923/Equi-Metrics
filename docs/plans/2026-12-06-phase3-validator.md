# Phase 3 — Fact-Checking Validator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Check every `RacePreview` claim against the data (horse, rank, field, value, comparison), retry once with the failures, drop what still fails, and measure the unsupported-claim rate before and after.

**Architecture:** The preview schema moves to `app/llm/preview.py` and gains an optional structured `comparison`. `app/llm/validate.py` builds per-field facts (model ranking, context, jockey/trainer stats) and checks each reason. `agent.py` swaps `check_preview` for the validator and returns `verified` / `partial` / `fallback`. `scripts/eval_previews.py` runs 50 fields with rotating questions.

**Tech Stack:** Python 3.13, pydantic, pandas, Phase 2's agent/tools/clients, local Ollama `qwen3.5:9b`.

**Spec:** `docs/specs/2026-12-06-phase3-validator-design.md`

## Global Constraints

- Work from `backend/` with `.venv/bin/python`. Baseline before this plan: **230 tests pass**. Existing tests stay green; Phase 2 tests change only for the `"ok"` → `"verified"` rename and the move of `check_preview` into the validator.
- Branch `phase-3-validator`; commit locally, **no Co-Authored-By trailer**. Never push to `main`.
- CI never calls a real LLM.
- RPR/TSR and every `FORBIDDEN_COLUMNS` entry stay uncitable.
- Nothing in `app/main.py` or any router imports the new code. No new dependencies.

## File Structure

- Create `backend/app/llm/preview.py` — `Comparison`, `Reason`, `Pick`, `RacePreview`.
- Create `backend/app/llm/validate.py` — `FieldFacts`, `build_facts`, `ClaimCheck`, `ValidationReport`, `validate_preview`, `prune`.
- Modify `backend/app/llm/agent.py` — use the validator, new statuses, reports, prompt.
- Modify `backend/scripts/eval_race_agent.py` — status rename.
- Create `backend/scripts/eval_previews.py`.
- Tests: create `tests/test_llm_validate.py`, `tests/test_eval_previews.py`; update `tests/test_llm_agent.py`, `tests/test_eval_race_agent.py`.
- Modify `TAKEAWAYS.md`, `ROADMAP.md`.

---

### Task 1: Schema and validator

**Interfaces:**
- Produces in `app/llm/preview.py`: `Comparison(kind: Literal["highest","lowest","rank"], scope: Literal["field","picks"] = "field", rank: int | None = None)`, `Reason(claim, field, value, comparison: Comparison | None = None)`, `Pick`, `RacePreview` (Phase 2 constraints unchanged).
- Produces in `app/llm/validate.py`:
  - `FieldFacts` dataclass: `context: dict`, `ranking: list[dict]`, `people: dict[str, list[dict]]` (name → stat dicts for each filter variant)
  - `build_facts(context: dict, ranking: list[dict]) -> FieldFacts`
  - `ClaimCheck(pick: int, reason: int, horse: str, field: str, ok: bool, errors: list[str])`
  - `ValidationReport(checks: list[ClaimCheck], errors: list[str])` with properties `total_claims`, `unsupported_claims`, `ok`
  - `validate_preview(preview: RacePreview, facts: FieldFacts) -> tuple[RacePreview, ValidationReport]`
  - `prune(preview: RacePreview, report: ValidationReport, ranking: list[dict]) -> RacePreview | None`

- [ ] Failing tests (`test_llm_validate.py`), planted errors: wrong Elo, invented horse, wrong rank, invented column, forbidden column, false "highest", wrong `rank` comparison, undeclared "best", wrong jockey win rate — each caught with a specific message and counted unsupported. Accepted: correct preview, rounded value, win rate as a percentage, `null` for missing data, jockey stats filtered by the race surface, "top pick" on `model_rank`, name without country suffix.
- [ ] Failing tests, comparisons: ties share the better rank; `picks` scope; missing values excluded; non-numeric field rejected; `rank` required iff `kind == "rank"` (schema).
- [ ] Failing tests, `prune`: drops failing reasons, drops picks with pick-level errors or no reasons left, replaces the summary with the deterministic ranking summary, returns None when nothing is left.
- [ ] Implement; full suite green; commit `Add fact-checking validator for race previews`.

### Task 2: Agent uses the validator

**Interfaces:**
- Consumes: Task 1.
- Produces: `AgentResult.status in {"verified", "partial", "fallback"}`, `AgentResult.first_report: ValidationReport | None`, `AgentResult.final_report: ValidationReport | None`; `agent.py` re-exports `Comparison`, `Reason`, `Pick`, `RacePreview`; `check_preview` removed.

- [ ] Update Phase 2 agent and eval tests for the rename; move `check_preview` tests to validator equivalents.
- [ ] Failing tests: verified first time (`first_report.ok`); failing claims → retry message lists them → verified (`first_report` not ok, `final_report` ok, `repaired`); failing twice → `partial` with only verified reasons and the deterministic summary; nothing verified → `fallback` with reason `"no verified claims"`; failure on the last step → pruned without a retry; the system prompt documents `comparison`.
- [ ] Implement; full suite green; commit `Validate agent previews and return verified, partial or fallback`.

### Task 3: Eval script

**Interfaces:**
- Consumes: `run_agent`, `sample_fields` and `_nearest_rank` from `scripts.eval_race_agent`.
- Produces: `python -m scripts.eval_previews run [--fields 50] [--seed 42] [--out results/phase3.jsonl]` and `report`; `question_for(index: int, ranking: list[dict]) -> str`; `summarize(rows) -> dict`.

- [ ] Failing tests: `question_for` rotates four templates deterministically and names the top two horses in the "why X above Y" one; a fake-client run writes rows with before/after claim counts and resumes; `summarize` math (claims generated/rejected, before/after rates, status rates, retry success rate, rejection reasons, comparisons declared, tool counts).
- [ ] Implement; full suite green; commit `Add Phase 3 preview validation eval`.

### Task 4: Live run, audit and write-up (needs Ollama)

- [ ] Run 50 fields, then `report`.
- [ ] Hand-audit ~40 random returned claims plus their summaries against the data; record the audit.
- [ ] Independent review of the branch; fix real findings test-first; re-run the eval if behavior changed.
- [ ] Write numbers into `TAKEAWAYS.md`; tick Phase 3 in `ROADMAP.md`, status line, fill the Phases 2 + 3 resume bullet.
- [ ] Merge into local `main`; push the branch (not `main`) and open a PR.
