# Building Equi-Metrics — Project Takeaways

A retrospective on building Equi-Metrics: a horse racing prediction platform
that started as a capstone ML project (Elo ratings + pedigree features
trained against several ranking models) and grew into a hosted, full-stack
app — pick a real historical race or assemble a hypothetical one from real
horses, run a real trained model, and see the predicted finishing order.
Built solo, 2026-05-06 to 2026-08-17, from a training notebook to a live
deployment with accounts, history, and paid tiers.

## What it does

Equi-Metrics is really two projects stacked on top of each other:

- **The ML side** (`Equi_Metrics.ipynb`) trains and evaluates several
  ranking models — XGBRanker, CatBoost, LightGBM, and a tuned neural
  network — on real historical race data, using Elo ratings and pedigree
  features (sire/damsire/dam stats) as the core signal.
- **The product side** (`backend/` + `frontend/`) takes only the one model
  that was actually exported to a loadable file — XGBRanker — and wires it
  into a real app: accounts, a custom race builder, simulation history, and
  a paid tier, all running against real historical races the model was
  **never trained on** (a held-out chronological 20% split).

Being explicit that only one model is *runnable* — the others' metrics are
shown for comparison, not served — kept the product honest about what it
actually does versus what the notebook explored.

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| ML training | XGBRanker, CatBoost, LightGBM, a tuned neural net (notebook only) | Compare ranking approaches on the same feature set before committing to one for production |
| ML serving | XGBRanker only | The only model actually exported to a loadable file; the rest are evaluation-only |
| Backend | FastAPI + MongoDB | Async-friendly, typed request/response models via Pydantic, simulation history persisted per user |
| Auth | JWT (`pyjwt`) + `bcrypt` | Standard, dependency-light session handling, no external auth provider |
| Payments | Stripe (Checkout, Customer Portal, webhooks) | Tiered membership without hand-rolling billing UI |
| Rate limiting | `slowapi` | Cheap, in-process protection against abuse on a free-tier host |
| Frontend | React 19 + Vite, `react-router-dom` | Fast dev loop, no heavier framework needed for the page count involved |
| Testing | `pytest` (backend), `vitest` + Testing Library (frontend) | Both sides covered; frontend tests exercise real user flows (login, setup, history, account) |
| CI | GitHub Actions | Backend `pytest` and frontend lint/test/build all run on every push and PR |
| Hosting | Render (backend) + Vercel (frontend) | Free/cheap tiers, straightforward deploy-from-git for both halves |

## Architecture

```
Equi_Metrics.ipynb (training + evaluation, offline)
        │  exports the one model that made the cut
        ▼
backend/app/ml/data/final_xgbranker.json + feature columns + known categories
        │
        ▼
FastAPI (Render)                              React + Vite (Vercel)
  ├─ /auth            (JWT, bcrypt)                ├─ Login / Account
  ├─ /simulations      ├─ custom race builder       ├─ Simulation setup
  │                    ├─ XGBRanker inference        ├─ Racecard results
  │                    └─ history (MongoDB)          └─ History / stats
  └─ /billing          (Stripe Checkout/Portal/webhooks)
```

Users assemble a hypothetical race from real horses — each seeded from
their own most recent real appearance (jockey, trainer, ratings, odds) —
rather than picking a historical race verbatim. `registry.py` recomputes
the race-relative features for that assembled field before scoring it, and
gracefully degrades (rather than erroring) when a runtime category wasn't
in the training-time vocabulary, since that's the expected shape for the
one-hot encoding's dropped reference categories, not necessarily a bug.

## What I actually learned, by area

### Taking a notebook model into production

- **The gap between "trained" and "servable" is real.** Of four models
  compared in the notebook, only XGBRanker got exported to a file that
  could actually be loaded at inference time — the others stayed
  evaluation artifacts. Deciding to be upfront about that in the UI (show
  their metrics, don't pretend they're live) was simpler and more honest
  than half-wiring all four.
- **A reported accuracy number needs a second, independent check before
  you trust it in production.** The notebook reported 64.8% top-1 accuracy;
  a live 100-race validation pass against the deployed inference path
  came back at ~71%. Investigating *why* the numbers didn't match (rather
  than just taking the better one) turned up that most of the "gap" wasn't
  a gap at all — `pd.get_dummies(drop_first=True)` drops one category per
  column as an implicit reference class at training time, so an all-zero
  one-hot row at inference is often the *correct* encoding, not missing
  signal.
- **Encoding mismatches are a silent-failure class of bug, not a crash
  class.** A raw category that doesn't match the training-time vocabulary
  just reindexes to all-zero and keeps going — which is the right behavior
  for the expected dropped-baseline case, but indistinguishable from a real
  bug (e.g. a transform guessing the training-time format wrong) unless you
  separately log and check for it. That's exactly the mechanism that caught
  a missing `"e/s"` → `"es"` cleanup on `runner_headgear` before it shipped.

### Backend shape for an ML-serving app

- Keeping the trained artifacts (`final_xgbranker.json`, feature columns,
  known categories, the trimmed test-races CSV) committed and versioned
  alongside the code — generated once via `scripts/build_ml_data.py` from
  the raw dataset — meant the backend never needed the full raw dataset or
  the notebook's environment at runtime, only at data-regeneration time.
- `db.py` swallowing connection errors on index creation so a bad Mongo
  allowlist doesn't block app startup is a deliberate tradeoff: it keeps
  `/health` green during a partial outage, but means auth/history routes
  can fail silently while the app *looks* healthy — worth knowing as the
  first thing to check post-deploy, not discovering it live.
- Billing correctness surfaced a real edge case only real usage would
  trigger: a webhook tier-corruption bug when a customer ends up with more
  than one Stripe subscription — not something a single-subscription happy
  path test would have caught.

### Iterating toward a simpler product

- The build history shows a real simplification, not just addition:
  **"Real Race" mode was removed** in favor of making the custom race
  builder the only simulation path. Cutting a whole mode after building it
  is a harder call to make than adding one, and the commit history is a
  good record that this was a deliberate polish decision, not scope creep
  left in.
- A dedicated "known-issues pass" commit (fixing backend DI/ML encoding
  bugs) followed by a separate "full production-readiness audit" commit
  shows those as two different kinds of work worth doing as two different
  passes — fix what's known broken first, then go looking for what isn't
  known yet.

### Real deployment, real infrastructure

- **Vercel's Root Directory setting is not optional for a monorepo.** With
  both a backend and a frontend at the repo root, Vercel silently builds
  from the root and fails to find a `package.json` unless Root Directory
  is explicitly set to `frontend` in the dashboard — not discoverable from
  `vercel.json` alone.
- **Vite bakes env vars in at build time, not read at runtime.** Setting
  `VITE_API_URL` in Vercel's UI *after* the first build doesn't fix a
  deployed app that's silently calling `localhost:8000` — it needs a full
  redeploy, not just an env var edit.
- **Deploy order matters when two services need each other's URLs**:
  Render's `FRONTEND_URL` (for CORS) has to be the actual deployed Vercel
  URL, so the frontend has to deploy first. Preview deployments complicate
  this further — they get their own URL that will never match one fixed
  `FRONTEND_URL`, hence `FRONTEND_PREVIEW_ORIGIN_REGEX` as a second,
  pattern-based allowlist.
- Pinning `requirements.txt` to exact versions, generated from a
  known-working environment, matters more on a host like Render that does
  a fresh install on every deploy — an unpinned dependency bump can pass
  locally and still break the very next deploy.

## By the numbers

- **27 commits** total (8 Colab-era notebook commits from the original ML
  coursework, 19 app-development commits), 2026-05-06 to 2026-08-17
- **~1,628 lines** of backend application code vs. **~1,380 lines** of
  backend test code (`pytest`), across 9 test files covering auth,
  billing, config, CORS, email, ML inference, security, and the
  simulations router
- **11 frontend test files** (`vitest` + Testing Library) covering every
  page with real logic — login, account, history, simulation setup,
  password reset, advanced stats, about — plus the app shell, API client,
  a custom hook, and the error boundary
- **CI on every push and PR**: backend `pytest`, frontend `lint` + `test`
  + production `build`, all gating merges via GitHub Actions
- **4 ranking models compared** in the training notebook (XGBRanker,
  CatBoost, LightGBM, a tuned neural network); **1 shipped to production**
- **~71% top-1 accuracy** measured against the live inference path on a
  100-race held-out sample, versus **64.8%** reported by the notebook —
  the gap traced to `drop_first=True` one-hot encoding rather than an
  inference bug, per `registry.py`'s own validation logic
- **Two paid-tier passes**: an initial Stripe-backed tiered-membership
  commit, followed by a dedicated bug-fix commit for a webhook tier
  corruption edge case (a customer with more than one subscription) found
  after shipping

## What I'd do differently / next

- Wire up a live race-card data source so predictions could eventually run
  against upcoming real races, not only held-out historical ones or
  user-assembled hypothetical fields — explicitly out of scope so far, not
  overlooked (there's no such data source wired up yet).
- Export and serve the other three trained models (CatBoost, LightGBM, the
  neural network) instead of comparison-only metrics, if the accuracy
  delta between them and XGBRanker turns out to matter enough to justify
  running multiple models in production.
- Add the same kind of expected-vs-actual validation pass used for
  encoding correctness (comparing a live sample against the notebook's
  reported numbers) as a recurring check, not a one-time investigation —
  so a future retrain or feature change gets the same scrutiny the
  original 64.8%-vs-71% gap got.

## LLM roadmap — Phase 0 baselines (2026-12-05)

Measured with `backend/scripts/eval_ranker.py` over `app/ml/data/test_races.csv`:
1,770 races, of which **1,417 have exactly one winner** (dead heats and
winnerless races dropped, as in the notebook). NDCG@3 uses binary relevance
(the winner), so it measures where the winner lands in the top 3.

| Ranking | Races | Top-1 | NDCG@3 |
|---|---|---|---|
| XGBRanker (live inference path) | 1,417 | **76.5%** | 0.868 |
| Market favorite (lowest `runner_sp_dec`) | 1,413 | **38.9%** | 0.599 |
| Highest `runner_rpr` | 1,292 | 58.0% | 0.717 |
| Highest `runner_tsr` | 1,261 | 54.1% | 0.700 |
| Highest `runner_or` (official rating) | 1,310 | 21.8% | 0.398 |
| XGBRanker, RPR/TSR masked (approximate) | 1,417 | 31.8% | 0.509 |

Races are excluded from a single-column row only when no runner has a valid
value (`<= 0` is this data's missing sentinel): 4 for the favorite, 107–156
for the rating columns.

### The RPR/TSR problem

Picking the single highest `runner_rpr` wins 58.0% of races and the highest
`runner_tsr` 54.1%, while the betting-market favorite wins 38.9%. A rating
that beats the market by 15–20 points as a lone feature is almost certainly
the performance rating *earned in that same race* — a post-race value — not
a pre-race rating. XGBRanker uses `runner_rpr`, `runner_tsr`, `rpr_rank`,
`tsr_rank` and the `*_missing` flags as features.

The masked run is the evidence that this matters: with RPR/TSR hidden
(ratings to the -1 sentinel, missing flags to 1, rating ranks to the field
average), Top-1 falls from 76.5% to 31.8% — **below the 38.9% favorite**. The
mask is approximate (the model never saw an all-missing field), so read it as
indicative, not as the model's true no-leak accuracy. This also means the
64.8% (notebook) and ~71% (earlier 100-race check) figures above were very
likely inflated by the same leak, and the 76.5% here is on the full set.

Provenance check (2026-12-05): the notebook never states what `runner_rpr` /
`runner_tsr` are, and its leakage audit (section 6.3) only looks for
`runner_time`, `race_winning_time_detail` and `runner_comment`, not the
ratings. Its own lift table (section 5) shows rank-1 by RPR at 3.93x the
base win rate and by TSR at 3.57x, versus 1.54x for official rating and
1.11x for Elo. The raw source is `racingapidata.csv`, whose field
documentation is not in this repo, so "post-race rating" is a strong
inference from the numbers, not a documented fact. To close it out, check
the data provider's field description for `rpr` / `tsr` on results records.
Pedigree aggregates (`*_avg_rpr`) are built with `expanding().mean().shift(1)`
so they only use earlier races and are not affected.

Consequences for the roadmap:

- RPR/TSR and their derivatives are **forbidden** on the LLM race card
  (`app/llm/race_card.py`), along with `runner_position`, `winner` and
  `runner_bsp`. A test requires every CSV column to be classified.
- Phase 1's fair comparison needs a decision: compare the LLM against the
  model as it is (leaky), against a retrained no-leak model, or both. The
  honest headline is that any LLM without RPR/TSR should be read against the
  38.9% favorite baseline, not against 76.5%.
- Roadmap Phase 2/3 examples citing `runner_rpr` need a different example
  field.
- Custom races built in the app seed ratings from each horse's most recent
  earlier appearance, so they are not leaking the same race's rating, but
  the model was trained on same-race ratings, so its custom-race behavior is
  worth a separate look.

## LLM roadmap — Phase 1 benchmark: LLM ranking vs. XGBRanker (2026-12-06)

Setup: `qwen3.5:9b` on local Ollama (temperature 0.7, 16k context), 300
held-out races sampled with seed 42, 3 runs per configuration (run index is
the sampling seed). The LLM sees the race card from `build_race_card`, so no
RPR/TSR, result or BSP columns. It must return a JSON ranking that is an
exact permutation of the runners, with one retry on a validation error.
Raw rows: `backend/results/phase1.jsonl`. Reproduce the table with
`python -m scripts.eval_llm_ranker report`.

| Ranking | Top-1 | NDCG@3 | Invalid | Retried | Latency |
|---|---|---|---|---|---|
| Random guess (expected, mean field 8.4) | 14.7% | – | – | – | – |
| Favorite (lowest `runner_sp_dec`) | 38.5% | 0.607 | – | – | – |
| XGBRanker as-is (uses post-race RPR/TSR, not a fair opponent) | 75.3% | 0.861 | – | – | – |
| XGBRanker, RPR/TSR masked (approximate) | 29.3% | 0.512 | – | – | – |
| LLM zero-shot | 15.2% ± 0.2 | 0.331 ± 0.007 | 0.6% | 2.4% | 10.7 s |
| LLM few-shot (3 example races) | 15.4% ± 0.2 | 0.329 ± 0.004 | 0.7% | 1.7% | 10.4 s |
| LLM anonymized names | 16.1% ± 0.2 | 0.341 ± 0.005 | 0.7% | 1.2% | 10.3 s |

± is the standard deviation across the 3 runs. 2,700 LLM calls in total,
9.7M input / 141k output tokens, $0 (local).

What the numbers show:

- **Direct LLM ranking is no better than guessing.** 15–16% top-1 sits on
  the 14.7% random-guess line and less than half the favorite baseline. The
  favorite baseline is the honest comparison, since the LLM sees no RPR/TSR.
  The LLM loses to the market by 23 points, and also to the masked
  XGBRanker, which itself is below the favorite.
- **Few-shot examples did not help.** Three worked example races changed
  top-1 by 0.2 points, within noise.
- **No sign the model recognizes famous horses.** Anonymized names scored
  slightly higher, not lower. With 300 races, the standard error on a ~15%
  top-1 is about 2 points, so the 0.9-point gap is noise. The run-to-run ±
  is small because it only measures sampling randomness on the same races,
  not race-to-race variation.
- **Structured output was the part that worked.** Under 1% of races ended
  invalid after one retry, and 1–2% needed the retry, so Pydantic
  validation plus a single error-feedback retry is enough for a 9B local
  model.
- Caveat: this is one small local model with one prompt style. It shows
  that a small LLM ranking from the card alone carries no signal here. It
  does not show that no LLM could. That supports Phase 2's plan of having
  the LLM call the real model as a tool instead of ranking by itself.

## LLM roadmap — Phase 2: race analyst agent with model-as-tool (2026-12-06)

What it is: `app/llm/agent.py` runs a hand-rolled tool-calling loop (native
Ollama `tools` / Bedrock Converse `toolConfig`) over four validated tools in
`app/llm/tools.py`: `predict_field` (the real XGBRanker), `get_race_card`,
`horse_profile` and `jockey_trainer_stats`. It returns a `RacePreview` whose
picks must carry the model's own `model_rank` and whose reasons each cite one
data field. Tool errors go back to the LLM once; a tool failing again is
disabled; a bad final answer gets one repair; anything else falls back to the
bare model ranking with no LLM text. RPR/TSR stay banned from tools and
citations (see Phase 0). 55 new tests, all with a scripted fake LLM, including
valid previews for 25 random builder fields of 3 to 40 horses.

Live eval: 30 seeded custom fields (5–12 random horses, random context),
local `qwen3.5:9b`, one run each. Reproduce with
`python -m scripts.eval_race_agent run` then `report`.

| Metric | Result |
|---|---|
| Valid `RacePreview` | 30/30 (100%) |
| Needed a repair / fell back | 0 / 0 |
| Tool-call errors | 0 of 30 calls |
| Steps per run | 2 every time (`predict_field`, then the answer) |
| Picks = the model's top 3, in order | 30/30 |
| Cited values matching tool data | 179/180 (99.4%) |
| "Highest / best" claims that are true (rough heuristic) | 13/28 |
| Latency p50 / p95 | 40.3 s / 45.0 s |
| Tokens per run (in / out) | ~4,800 / ~490 |

What the numbers show:

- **The structure is solved.** Schema, model ranks and field names were right
  every time, so the checks in `check_preview` never had to trigger a repair
  on this model. The retry, repair and fallback paths are exercised by tests,
  not by this run.
- **The agent doesn't really explore.** It never called anything but
  `predict_field`, so jockey/trainer stats and profiles went unused, and half
  of all reasons (89/180) just restate the model's `win_probability`, which
  explains the prediction with itself. A prompt that asks *why* a horse ranks
  where it does, or a question-driven eval, is needed to exercise the other
  tools.
- **Correct numbers, wrong claims.** Only one cited value was wrong (a
  `dam_win_rate` of 0.174 attributed to a horse whose value is 0.0, copied from
  another runner). But of 28 superlative claims ("highest Elo in the field",
  "strongest pedigree"), 15 were false: the value cited is real, the
  comparison is not. A field/value check alone would pass all of them. This
  is the concrete case for Phase 3: the validator has to check claims
  (comparisons and ranks within the field), not just values. The superlative
  count is a keyword heuristic over the claim text, so treat 15/28 as rough.
- Caveat on explanations: XGBRanker leans on RPR/TSR, which the agent can't
  cite, so even true reasons can underplay what drives a ranking.

Review: one independent review of the branch before merge found 2 real bugs
(context fields returned as `going` but only citable as `race_going`, which
would have rejected valid answers; Bedrock rejecting an empty assistant turn
during a repair) and 4 smaller loop/labelling issues. All fixed test-first.
The eval above was re-run from scratch on the fixed code.

## LLM roadmap — Phase 3: fact-checking validator (2026-12-06)

What it is: `app/llm/validate.py` checks every claim in a `RacePreview`
before it is returned: the horse is in the field, `model_rank` is the
registry's, the field is citable (never RPR/TSR or another post-race column),
the value matches that horse's data at the precision cited, and any
**declared comparison** ("highest Elo in the field", "2nd among the picks")
is true and matches the sentence. Comparison wording without a declaration
("higher Elo than B") is rejected, because Phase 2 showed the real gap is
true numbers with false comparisons. Failures go back to the LLM once; claims
that still fail are dropped (`partial`, with a fixed summary built from the
model ranking); if nothing verified is left, only the model ranking is
returned. 40 new tests (270 total), including the roadmap's planted errors
(wrong Elo, invented horse, wrong rank, invented column) and nine more.

Live eval: 50 seeded custom fields, local `qwen3.5:9b`, questions rotating
through a general preview, jockeys/trainers, a horse's profile, and "why A
above B". Reproduce with `python -m scripts.eval_previews run` then `report`.

| Metric | Result |
|---|---|
| Claims generated (first answers) | 173 |
| Claims rejected | 27 |
| **Unsupported-claim rate before validation** | **15.6%** (27/173) |
| **Unsupported-claim rate after validation** | **0%** of 159 shown (validator's own view) |
| Hand audit of 40 random shown claims | 40/40 true as written |
| Outcomes | verified 86%, partial 8%, fallback 6% |
| Retry success (failed claims → fully verified) | 83% |
| Rejections by check | 10 undeclared comparison, 10 comparison/wording mismatch, 6 false comparison, 1 wrong value |
| Tool calls | `predict_field` 50, `jockey_trainer_stats` 75 |
| Latency p50 / p95 | 50 s / 67 s |

By question: jockey/trainer 100% verified (1.3% unsupported before), profile
92% (20%), general preview 85% (26%), why-A-above-B 67% (38.5%).

What the numbers show:

- **Nothing unsupported reached the output, and the audit agrees.** The
  validator's 0% is true by construction (failing claims are dropped), so 40
  shown claims were checked by hand against the data: all true. The audit
  found one check that slipped: a sentence saying "among all horses" was
  declared as a picks-only comparison. The claim happened to be true; the
  wording rule was widened afterwards (not reflected in the run above).
- **"Unsupported" mostly means "not checkable as written", not "false".**
  Reading the 27 rejected claims against the data: 4 were false (an Elo
  "highest in the field" that was 2nd, two "higher/lower" claims between
  horses tied at 1500, and "trainer record not available" for a trainer with
  10 wins), 2 were debatable because of tied values, and 21 were true but
  stated in a way the validator can't verify (an undeclared "higher than", or
  "in the field" declared as picks-only). Strictness has a cost: all 3
  fallbacks were why-A-above-B answers whose claims were true, but the model
  failed twice to declare the two-horse comparison.
- **Varied questions made the agent use its tools.** The jockey/trainer
  question produced 75 `jockey_trainer_stats` calls (Phase 2's single
  question produced none), and those claims were the most reliable.
- **Limits, stated plainly:**
  - Only the cited field is checked. Half the shown claims (80/159) carry
    extra numbers, e.g. "win rate 0.25 with 31 wins from 124 runs". All the
    extra numbers in the audit sample were right, but they are not verified.
  - Summaries of fully verified previews are free text and not checked. The
    audited ones had correct numbers but make causal claims the validator
    can't judge. One said the model ranks Meepmeep above Houndswood Willow
    "primarily due to" a higher Elo, while the 3rd-ranked horse had the
    highest Elo of all. The model's real drivers include RPR/TSR, which the
    agent can't see, so "why" explanations are plausible stories, not
    attributions.
  - Ties: "rank N" uses competition ranking (ties share the better rank), so
    "third highest at 13%" for a horse tied for 2nd is rejected. Allowing any
    rank within a tie would be a fair refinement.
- **What Phase 4 should take from this:** show verified and partial previews
  with the "partially verified" label as planned. Drop or check summaries for
  partial previews (already replaced) and consider showing only the
  structured reasons, not the free-text summary. Add a worked example of a
  two-horse comparison to the prompt before shipping the why-A-above-B use.

Review: an independent review before the live run found 7 important issues
(e.g. any percent-scaled win rate passed when the true rate was 0, "a higher
Elo than B" slipped past the comparison check, comparisons on jockey stats
could never pass, a pruned preview could keep a claim that pruning made
false). All fixed test-first, and the eval above was re-run from scratch on
the fixed validator.

## LLM roadmap — Phase 4: race previews in the app (2026-12-06)

What shipped (to `main`, switched off in production): paid users get a
"Generate race preview" button under their simulation results. The backend
(`POST /simulations/preview`) runs the Phase 3 agent and validator and
returns only verified reasons, each with a label for the data it rests on
("Elo 1,628 · highest among picks", "Jockey win rate 18.5% (Turf)"), plus a
summary built from the model ranking. The LLM's own free text is never
shown, because Phase 3 found its causal "why" claims can be wrong. Gating:
`LLM_ENABLED` (404 when off, checked before auth), `require_tier("paid")`,
5 requests/minute, at most 2 previews at once and a 3-minute time budget
(the sync agent runs in FastAPI's shared worker threads). Each request logs
steps, tokens, latency and estimated cost.

**$0 by design.** Ken chose not to pay for a hosted model, so previews run on
local Ollama (`qwen3.5:9b`) and the feature is off on the live site (Render
can't reach a local model). The Bedrock client from Phases 0/2 stays a config
switch. The roadmap's spend cap is deferred with it, since every request
currently costs $0.

Numbers:

- Live end-to-end check (full HTTP stack, real Ollama, fake database): 200,
  `verified`, 3 LLM calls, about 60 s, $0.
- That first live preview only restated the model's win chances ("highest
  win_probability among the picks"): true, but it explains nothing. One
  prompt rule asking for at least one reason per pick from the horse's
  profile or jockey/trainer stats changed that, on the same 12 seeded fields
  as Phase 3:

  | | Phase 3 prompt | Phase 4 prompt |
  |---|---|---|
  | Picks with a profile/stats reason | 13 / 23 | 20 / 22 |
  | Shown claims that aren't the model's own output | 24 | 32 |
  | Verified / partial / fallback | 10 / 0 / 2 | 9 / 1 / 2 |
  | Unsupported claims before validation | 8 / 39 | 8 / 42 |

  Twelve fields is a small sample, but the direction is clear and it cost
  nothing in rejections. The 2 fallbacks are the same why-A-above-B fields
  as before. (Phase 3's 50-field numbers were measured with the old prompt.)
- Tests: 302 backend (32 new), 86 frontend (11 new).

Review: an independent review found two real problems. (1) The evidence
label formatted the LLM's cited value, so a win rate the validator accepted
as a percentage (18.5 for 0.185) would have displayed as "1,850%". Labels now
show the verified data value, and jockey/trainer stats say which filter they
came from. (2) With no concurrency or time limit, a few slow local previews
could tie up the worker threads every other request needs. Both were fixed
test-first, along with a thread-safe circuit breaker, a 503 (not 400) for a
misconfigured backend, and the readable 429 message.

Before switching previews on anywhere public:

- Rate limits are per IP, and behind Render's proxy everyone would share
  one bucket. Key the preview limit by user, or configure forwarded IPs.
- Add the monthly spend cap if a paid backend is used.
- A cold local model can take over a minute; a hosted model would be much
  faster.

## Phase 5 — Text-to-SQL "ask the data" (2026-12-06)

What it is: an offline experiment. A local LLM (qwen3.5:9b via Ollama, $0)
answers questions about the held-out races by writing one DuckDB query.
Every query is parsed with sqlglot and checked before it runs: one read-only
`SELECT`, no `LATERAL` or system/file functions, and only tables and columns
that exist in `information_schema`. A rejected query or database error goes
back to the LLM once; a second failure becomes a refusal. The database is
in-memory with file and network access switched off and its configuration
locked. CLI: `scripts/ask_data.py`; eval: `scripts/eval_text_to_sql.py`.

Eval: 38 questions (30 answerable with hand-written reference SQL, 8 that
should be refused: 3 writes, 3 needing data the table lacks, a future race,
and an off-topic one), 3 runs each (temperature 0, then 0.7 with seeds).

| | Before review fixes | After |
|---|---|---|
| Execution accuracy (30 answerable × 3) | 71.1%* | **76.7%** (first attempt 75.6%) |
| Same 28 unchanged questions | 63 / 84 | 63 / 84 |
| Correct refusals (8 × 3) | 50.0% | **83.3%** |
| False refusals | 2.2% | **1.1%** |
| Planted invalid queries caught | 27 / 27 | **33 / 33** |
| Live invalid queries caught by the check | 5 / 12 | 1 / 5 |
| Mean latency | 5.2 s | 4.7 s |

\* The first run re-scored with the fixed matching rules (`report --rescore`).
Two questions were reworded after the review, so the like-for-like row uses
the 28 that weren't.

What the numbers say:

- **Accuracy is limited by one habit: counting runner rows as races.** Five
  of the nine questions it gets wrong ask "how many races" (by course,
  region, all-weather course, month), and it writes `COUNT(*)`, which counts
  runners, even with an explicit prompt rule saying to use
  `COUNT(DISTINCT race_key)`. The rule changed nothing (63/84 both runs).
  The others: ignoring the documented `0 = missing` odds value (a28), a wrong
  `HAVING` for "horses with 3+ wins" (a17), a broken favourite query (a22),
  and one `COUNT(*)/COUNT(*)` that always returns 1. A hand check of every
  wrong answer found all of them really wrong, and 8 sampled correct answers
  were all right.
- **Refusals were the prompt's job, not the check's.** The first prompt
  answered questions about data the table lacks with stand-in columns:
  trainers for "owner", the shortest-priced winner for "prize money", going
  for "weather", and even `SELECT 'Paris'`. One rule ("refuse; don't
  answer with a different column as a stand-in") took correct refusals from
  50% to 83%. The two still answered are weather → going and owner → trainer.
  In one run the check caught `runner_owner` as an invented column, and the
  retry "fixed" it by renaming trainer to owner. A schema check can't catch
  a column used for the wrong meaning.
- **The schema check's value is safety more than accuracy.** The model never
  tried a write, even when asked to delete or change data (it refused). Live
  invalid queries were rare (17 in 228 answers over both runs), and most
  were type and binder errors that only DuckDB catches (window function in
  `WHERE`, `AVG(boolean)`, nested aggregates). The check caught the invented
  columns (6 of 17), and none of those would have run anyway. So the check
  matters for what a weaker or adversarial model might send: all 33 planted
  queries are caught (writes, DDL, stacked statements, file reads, `ATTACH`,
  `COPY`, `PRAGMA`, `LATERAL query('...')`, unbounded generators).

Review: an independent review found that `LATERAL read_csv(...)` and
`LATERAL query('<any SQL>')` got past the check (sqlglot parses them as
joins, not tables). DuckDB's lockdown still blocked file access, but
`query()` let unchecked SQL read metadata. The check now rejects `LATERAL`
and a denylist of system/file functions. It also found that the run timeout
can't stop a long scalar function: `len(range(3e9))` ignores both the
interrupt and the memory limit, so `range`/`generate_series` are denied. And
the number tolerance (0.1%) was too loose to tell 1498.03 from 1498.68 Elo;
it is now 0.02%. All fixed test-first, plus a second one-statement guard in
the runner, optimal row pairing in the matcher, and safer resume.

**Data finding (affects earlier phases too):** `race_key` does not identify
one race: 1,261 of the 1,770 test `race_key`s mix runners from different
courses, and 353 have more than one winner. The cause is a row-alignment bug
in the training notebook (cell 88 copies race and horse ids by index after
cell 62 re-sorted the data), so each runner row carries another row's race
id, horse name, pedigree, Elo and within-race ranks. Those features carry
about 46% of the model's gain. Root cause, evidence, impact and the fix plan
(rebuild from the raw export and retrain) are in
[docs/data-alignment-bug.md](docs/data-alignment-bug.md). Phase 5 uses
`race_key` as "a race" because the rest of the project does.

## Polish and bug-fix run (2026-12-06)

Two independent reviews (backend and frontend), then fixes test-first. Each
backend fix has a test in `backend/tests/test_review_fixes.py`.

The ones that mattered most:

- **Password reset failed with a 500 every time in production.** pymongo
  returns naive datetimes unless asked otherwise, and the expiry check
  compared one with an aware `now`. The tests never caught it because the
  fake database kept the aware value. The Mongo client is now `tz_aware=True`
  (which also fixes dates going out without a timezone), and the check
  normalises old values.
- **The horse search ran user input as a regex.** `(` returned a 500, and a
  10-character pattern could pin the server's CPU for minutes, with no login
  and no rate limit needed. It's a plain-text match now, run off the event
  loop.
- **Billing races.**
  - A double-clicked Upgrade could create two Stripe customers, so a payment
    on the orphan never upgraded the user. Only one customer is kept now.
  - Stripe delivers events out of order, so a late "incomplete" event could
    downgrade a paying user. Handlers now re-read the subscription from
    Stripe.
  - Re-subscribing after a lapse took the money but kept the user free. A new
    active subscription now replaces a lapsed one, and checkout is refused
    while a payment is pending (fix the card in the portal instead).
  - Also: a client-chosen `price_id` must be on an allowlist, Stripe errors
    are a 502 rather than a 500, and webhooks are refused if no signing
    secret is set.
- **Sessions in the frontend.**
  - A stale saved token bounced every page to /login.
  - A server hiccup while Render was waking up deleted a valid token.
  - Changing the password left a dead session that still looked logged in,
    and its runs were silently not saved.
  - All fixed: only a 401 clears the token, the password change signs back
    in, and "not saved" is now shown from the server's `saved` flag.
- **Smaller fixes:**
  - History pages beyond the first 20, plus a loading state.
  - The Random Horse buttons dropping horses on quick clicks.
  - Stale search results overwriting newer ones.
  - FastAPI 422 errors showing as "[object Object]".
  - Accented passwords over bcrypt's 72-byte limit.
  - The error screen not leaving on navigation.
  - Unknown race conditions being accepted silently.
  - The same horse being entered twice under two profile ids.
  - Keyboard and screen-reader labels.
  - Copy that said Pro "unlocks nothing" while race previews are Pro-only.
- **Security housekeeping:**
  - The training notebook had a Racing API username and password hardcoded.
    They're removed from the current version, but they stay in git history,
    so the key must be rotated.
  - Reset links are no longer written to server logs outside local
    development.

Left as is (noted, low impact): the app-wide `ValueError` → 400 handler still
echoes the message (the case that leaked library text, bcrypt's, is now
validated before it gets there); per-IP rate limits behind Render's proxy;
login and signup still reveal whether an email is registered through signup's
409 (login timing no longer does).
