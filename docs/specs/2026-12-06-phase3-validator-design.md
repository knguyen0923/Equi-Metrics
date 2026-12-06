# Phase 3 — Fact-Checking Validator: Design

**Date:** 2026-12-06
**Roadmap:** `ROADMAP.md`, Phase 3
**Depends on:** Phase 2 (merged locally): `app/llm/agent.py`, `app/llm/tools.py`, `scripts/eval_race_agent.py`

## Goal

Reject any preview claim that doesn't match the data before a user could see it, and measure the unsupported-claim rate before and after validation.

## Decisions (agreed with Ken, 2026-12-06)

- **Comparisons are structured and checked.** Phase 2 found 179/180 cited values correct but only 13/28 "highest/best" claims true, so value checks alone are not enough. A reason may declare a `comparison`, which the validator checks against the field's data. Claim text that makes a comparison without declaring one is rejected.
- **The eval uses a mix of questions** so jockey/trainer and profile tools (and their values) get exercised, not only `predict_field`.
- **Failing claims are dropped:** after one retry, failing reasons (and picks with a wrong horse or rank, or no reasons left) are removed and the preview is marked `partial`. If nothing verified remains, the result is the model ranking only.
- `validate.py` replaces Phase 2's `check_preview`, so there is one checker.
- Delivery as Phase 2: branch `phase-3-validator`, merged into local `main`, pushed as a branch with a PR; Ken merges.

## Components

### 1. Preview schema (`app/llm/preview.py`, moved out of `agent.py`)

```
Comparison { kind: "highest" | "lowest" | "rank", scope: "field" | "picks" = "field", rank: int >= 1 | null }
Reason     { claim, field, value, comparison: Comparison | null = null }
Pick       { horse, model_rank, reasons (>= 1) }
RacePreview{ picks (1-3), summary }
```

`rank` is required when `kind == "rank"` and must be null otherwise. `agent.py` re-exports the models.

### 2. Validator (`app/llm/validate.py`)

`build_facts(context, ranking) -> FieldFacts`: the model ranking rows (model rank, win probability, profile fields), the race context, and jockey/trainer stats for each horse's jockey and trainer, computed through the same tools the agent uses. Stats are kept unfiltered and filtered by the race's surface, distance category, and both, since the LLM may call the tool with those filters.

`validate_preview(preview, facts) -> (preview, ValidationReport)` checks, per pick then per reason:

| Check | Fails when |
|---|---|
| horse in field | the name is not in the field (exact, or without its country suffix when unambiguous; normalized to the full name) or picked twice |
| model rank | `model_rank` differs from the registry's output for that horse |
| field allowlisted | `field` is forbidden (post-race) or not in `CITABLE_FIELDS` |
| value | the value differs from the horse's data: numbers within 1% or 0.01; `*_win_rate` also accepted as a percentage; strings case-insensitive; `null` matches missing data (also `"n/a"`/`"none"`). Jockey/trainer fields match any of the four filter variants for that horse's jockey/trainer |
| comparison | declared: the field must be numeric and the horse's value must be highest / lowest / at rank N (ties share the better rank) among non-missing values in the scope (`field` = all runners, `picks` = the picked horses) |
| undeclared comparison | the claim text has comparison wording (superlatives such as highest/best/strongest/top/most, or "<word>er than" / "more/less/better/worse than") but no `comparison`, unless the field is `model_rank` (the model's own ranking, already checked) |

A pick-level failure (horse, rank) marks all of that pick's reasons unsupported. The report holds one `ClaimCheck(pick, reason, horse, field, ok, errors)` per reason, plus `errors` (the flat list of messages for the LLM), `total_claims`, `unsupported_claims` and `ok`.

`prune(preview, report, ranking) -> RacePreview | None` keeps only verified reasons and picks. Because the free-text summary may repeat a dropped claim, a pruned preview's summary is replaced by a deterministic one built from the model ranking ("The model ranks A first (51%), B second (25%) and C third (17%).").

### 3. Agent changes (`app/llm/agent.py`)

- The system prompt explains `comparison` and asks the LLM to declare every comparison it makes.
- Final-answer flow: a parse error gets one repair (as before); a validated answer with no failures is `verified`; otherwise the specific failures go back for one retry (if a step is left); if the retry still fails, the pruned preview is returned as `partial`, or `fallback` with no LLM text if nothing survived.
- `AgentResult.status` is `"verified" | "partial" | "fallback"` (Phase 2's `"ok"` becomes `"verified"`), with `first_report` (validation of the first parsed answer: the "before") and `final_report` (of what is returned: the "after").

### 4. Eval (`scripts/eval_previews.py`)

50 seeded custom fields (Phase 2's `sample_fields`, seed 42), one agent run each on local `qwen3.5:9b`, questions rotating through four templates: the default preview; jockeys and trainers of the top picks; what in the top pick's profile supports the model; why the model ranks X above Y (names from the model ranking). Resumable JSONL as in Phase 2.

Report: claims generated, claims rejected (first answer), unsupported-claim rate before (first answer) and after (returned preview, 0% by construction), verified / partial / fallback rates, retry success rate (first answer failed → retried answer fully verified), rejection reasons by check, comparisons declared, tools used.

**Independent "after" check:** the validator's own "after" rate is 0% by construction, so a random sample of ~40 returned claims is hand-audited against the data (does the sentence, not just the field/value, hold?). The audit result is reported next to the validator's numbers.

## Testing

Test-first, no real LLM in CI:

- **Planted errors** (roadmap): hand-written previews with a wrong Elo, an invented horse, a wrong rank and an invented column, each caught with a specific message. Also: a forbidden column, a false "highest" comparison, a wrong `rank` comparison, an undeclared "best" claim, a wrong jockey win rate, a win rate given as a percentage (accepted), a rounded value (accepted), a missing value cited as `null` (accepted).
- Comparison semantics: ties, `picks` scope, missing values excluded, non-numeric field rejected, `rank` required for `kind="rank"`.
- `prune`: drops failing reasons and picks, returns None when nothing is left.
- Agent: verified first time; failures → retry → verified (`first_report` has the failures); failures twice → `partial` with only verified reasons; nothing verified → `fallback`; failure on the last step → pruned without a retry. Phase 2's agent tests keep passing with `"ok"` renamed.
- Eval helpers: question rotation is deterministic, summary math on hand-made rows.

## Out of scope

Routes and UI (Phase 4), checking the free-text `summary` of a fully verified preview (a limitation; the hand audit covers summaries too), multiple runs per field.

## Done when

The before and after unsupported-claim rates (plus the hand audit) are in `TAKEAWAYS.md`, and the planted-error tests run in CI.

## Changes after review (2026-12-06)

An independent review before the live run found false accepts and rejects. All fixed test-first:

- **Value tolerance follows the cited precision** (1535 and 1535.3 match 1535.307; 0.8 or "100%" does not match 0.0). The old 0.01 absolute tolerance accepted any percent-scaled rate when the true rate was 0. Bools never match numbers.
- **Comparisons work on jockey/trainer fields**, and pass if they hold in one consistent stats variant (all unfiltered, or all filtered by the race's surface, etc.).
- **Claim wording must agree with the declared comparison**: kind (says "lowest" but declares highest), scope (says "the field" but declares picks), and ordinal (says "second" but declares rank 3).
- **Comparison wording is broader**: bare comparatives (higher, stronger...), "than", "ahead of", "tops", "outranks". Ordinary phrases ("most recent", "rather than") and horse/jockey/trainer names are ignored. On `model_rank`, only "top pick"-style phrases are allowed, and only for the model's rank-1 horse. Declaring a comparison on `model_rank` is rejected.
- **Picks scope** uses only valid, distinct picks.
- **Pruning repeats until every returned claim verifies**, since dropping a pick can change a picks-scope comparison.
- **`retry_success_rate`** counts only runs whose repair was for failed claims (`validation_retried`), not parse repairs.
