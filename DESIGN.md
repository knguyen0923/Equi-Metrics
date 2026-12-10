# Equi-Metrics — Design

## Overview

Equi-Metrics predicts the finishing order of horse races. A training notebook
(`Equi_Metrics.ipynb`) compares four ranking models (XGBRanker, CatBoost,
LightGBM, a tuned neural net) on Elo and pedigree features. The one exported
model, XGBRanker, is served by a FastAPI backend behind a React app: users
build a race from real horses in the held-out 20% of races, run the model,
and keep a history of runs. Around the model sits an LLM layer that explains
predictions but never makes them: a tool-calling agent whose claims are
fact-checked against the data before anyone sees them (paid tier, off in
production), and an offline text-to-SQL CLI.

## Architecture

```
Equi_Metrics.ipynb (offline training + evaluation)
   │ exports final_xgbranker.json
   ▼
scripts/build_ml_data.py ──► backend/app/ml/data/  (model, feature columns,
                                                     known categories, test_races.csv)
   │
   ▼
FastAPI backend (Render)                          React + Vite frontend (Vercel)
 ├─ /auth         JWT + bcrypt, password reset      Login, Account, ResetPassword
 ├─ /simulations  custom-run → ml/registry.py       SimulationSetup → Results
 │                history (MongoDB), stats          History, AdvancedStats
 │                /preview → llm/agent.py           "Race preview" panel (paid)
 │                           → llm/validate.py
 └─ /billing      Stripe Checkout, Portal, webhooks
```

- **Inference** (`backend/app/ml/registry.py`): seeds each chosen horse from
  its most recent real appearance, recomputes race-relative features for the
  assembled field, one-hot encodes against the training vocabulary and
  scores with XGBRanker.
- **Race preview** (`backend/app/llm/`): `agent.py` runs a tool-calling loop
  over `tools.py` (`predict_field`, `get_race_card`, `horse_profile`,
  `jockey_trainer_stats`) and returns a `RacePreview`. `validate.py` checks
  every claim (horse, model rank, citable field, value, declared comparison);
  failures get one retry, then are dropped. Only verified reasons and a
  summary built from the model ranking are shown.
- **LLM clients** (`llm/client.py`): one interface with `OllamaClient` (local)
  and `BedrockClient`, wrapped with timeout, one retry and a circuit breaker.
- **Text-to-SQL** (`llm/ask_data.py`, `sql_check.py`, `sql_db.py`): an
  in-memory, locked-down DuckDB of the test races; every generated query is
  parsed with sqlglot and checked before it runs. CLI only, not in the app.
- **Evals** (`backend/scripts/eval_*.py`): run on demand against a real LLM;
  CI uses a fake LLM and fake Mongo collections (`backend/tests/fakes.py`).

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| ML training | XGBRanker, CatBoost, LightGBM, neural net (notebook only) | Compare ranking approaches on one feature set |
| ML serving | XGBRanker via `xgboost` | The only model exported to a loadable file |
| Backend | FastAPI, Pydantic, MongoDB (`pymongo`) | Typed request/response models; per-user history |
| Auth | `pyjwt` + `bcrypt` | No external auth provider needed |
| Payments | Stripe Checkout, Customer Portal, webhooks | Paid tier without hand-built billing UI |
| Email | Resend (via `httpx`) | Password-reset emails |
| Rate limiting | `slowapi` | In-process limits on a small host |
| LLM | Ollama `qwen3.5:9b` locally; Bedrock client behind the same interface | $0 for development and evals; hosted option is a config switch |
| Text-to-SQL | DuckDB + sqlglot (dev dependencies) | No server; parse and check SQL before running it |
| Frontend | React 19, Vite, `react-router-dom` | Small page count, fast dev loop |
| Tests / CI | `pytest`; `vitest` + Testing Library; GitHub Actions | Backend tests, frontend lint/test/build on every push and PR |
| Hosting | Render (API, `render.yaml`), Vercel (frontend, `frontend/vercel.json`) | Deploy from git on free/cheap tiers |

## Key decisions

### Serve one model
- **Chose:** XGBRanker as the only live model; the others' metrics shown for comparison.
- **Over:** wiring all four notebook models into the app.
- **Because:** only XGBRanker was exported to a loadable file.

### The model predicts, the LLM explains
- **Chose:** the LLM calls XGBRanker as a tool; predictions come only from `app/ml/registry.py`.
- **Over:** letting the LLM rank horses itself.
- **Because:** in the Phase 1 benchmark the LLM ranked at 15–16% top-1, on the 14.7% random-guess line and below the 38.5% favorite baseline (`TAKEAWAYS.md`).

### Check every claim, drop what fails
- **Chose:** a validator that checks values and declared comparisons, retries once, then drops failing claims; the LLM's free-text summary is never shown.
- **Over:** showing LLM output as written, or checking values only.
- **Because:** Phase 2 found 15 of 28 "highest/best" claims false despite correct values, and Phase 3 found 15.6% of first-answer claims unsupported (`TAKEAWAYS.md`).

### Hand-rolled agent loop
- **Chose:** native tool calling in a small hand-written loop with max steps, one retry per tool error and a model-ranking fallback.
- **Over:** LangGraph.
- **Because:** PikaRAG measured no gain from LangGraph, and it avoids a new dependency (`docs/specs/2026-12-06-phase2-race-agent-design.md`).

### $0 LLM, off in production
- **Chose:** local Ollama with `LLM_ENABLED` false by default.
- **Over:** a hosted model with a monthly spend cap.
- **Because:** the owner chose $0; Render can't reach a local Ollama, so previews run locally only (`ROADMAP.md` Phase 4).

### Custom race builder only
- **Chose:** one simulation path, building a field from real horses.
- **Over:** keeping a separate "Real Race" mode (removed in commit `20a6937`).
- **Because:** one path to build, test and maintain.

### Schema check before SQL runs
- **Chose:** parse with sqlglot, allow one read-only `SELECT` on real tables/columns, deny `LATERAL` and system/file functions, plus a locked DuckDB.
- **Over:** relying on the database's own lockdown alone.
- **Because:** it rejects unsafe queries before execution (33/33 planted invalid queries caught, `TAKEAWAYS.md` Phase 5).

## Constraints

- **Budget:** $0 for LLM calls; free/starter hosting tiers (Render outbound IPs aren't static, so MongoDB Atlas needs a `0.0.0.0/0` allowlist).
- **Data:** predictions run only on held-out historical races; there is no live race-card source. The training data has a known row-alignment bug, so race ids, horse names, pedigree, Elo and within-race ranks don't match their result rows (`docs/data-alignment-bug.md`). `runner_rpr` / `runner_tsr` look like post-race ratings and are banned from anything the LLM sees.
- **No outcome leakage to the LLM:** result columns (`runner_position`, `winner`, `runner_bsp`) and RPR/TSR are kept off the race card, enforced by a test.
- **CI never calls a real LLM;** live evals run on demand from `backend/scripts/`.
- **Deploy quirks:** Vercel Root Directory must be `frontend`; `VITE_API_URL` is baked in at build time; `requirements.txt` is pinned to exact versions.

## How the design laws apply here

- **Zeigarnik effect.** **Here:** unfinished work is stated openly: previews are "off in production", partially verified previews carry that label, and the data-alignment bug is called out in the README.
- **Progressive disclosure.** **Here:** results show the model's ranking first; the race preview appears only when a paid user asks for one, and each reason shows the data it rests on.
- **Recognition over recall.** **Here:** API errors reach the user as readable messages (422 and 429 responses are formatted, not "[object Object]"), and a run that wasn't saved says so.
- **Occam's razor.** **Here:** one served model, one simulation path, a hand-rolled agent loop and an in-memory DuckDB instead of extra services or frameworks.
- **Tesler's law.** **Here:** the backend seeds each horse from its latest real run and recomputes race-relative features, so the user only picks horses and race conditions.
- **Default effect.** **Here:** `LLM_ENABLED` defaults to off, so a fresh deploy never calls an LLM by accident.
