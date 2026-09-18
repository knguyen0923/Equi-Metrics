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
