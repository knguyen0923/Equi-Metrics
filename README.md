# Equi-Metrics

**Live:** [equi-metrics.vercel.app](https://equi-metrics.vercel.app) ·
API: [equi-metrics-api.onrender.com/docs](https://equi-metrics-api.onrender.com/docs)

A horse racing prediction platform. Started as a capstone ML project —
Elo ratings and pedigree features (sire/damsire/dam stats) trained against
several ranking models (XGBRanker, CatBoost, LightGBM, a tuned neural
network) — and grew into a hostable full-stack app: assemble a
hypothetical race from real horses, run the model, and see the predicted
finishing order.

## How it's put together

```
backend/      FastAPI + MongoDB — auth, simulation history, ML inference
frontend/     React (Vite) — race/horse search, results, history, stats
ml-models/    Raw training data + the exported XGBRanker model (gitignored)
```

Only **XGBRanker** is wired up for live inference — it's the only model
that was exported to a loadable file. The other models' metrics are shown
for comparison in the UI, but aren't runnable. See
[backend/app/ml/registry.py](backend/app/ml/registry.py) for the inference
layer and [Equi_Metrics.ipynb](Equi_Metrics.ipynb) for how the models were
trained and evaluated.

Races are built with the custom race builder: pick real horses (each
seeded from its most recent real appearance — jockey, trainer, ratings,
odds) and a race context, and the model ranks that field. Horse data comes
from a held-out chronological 20% split the model was **never trained
on**. There's no live race-card data source wired up yet. See the module
docstring in `registry.py` for how a custom field is scored.

> **Known data issue:** the training data has a row-alignment bug, so race
> ids, horse names, pedigree, Elo and within-race ranks don't line up with
> the result rows they sit on, so a horse's seeded profile can carry
> another runner's details. Root cause and fix plan:
> [docs/data-alignment-bug.md](docs/data-alignment-bug.md).

## Running it locally

### Backend

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in MONGODB_URI and JWT_SECRET at minimum
uvicorn app.main:app --reload
```

`app/ml/data/` (the trimmed test-races CSV, feature columns, and known
category vocabulary the model needs at inference time) is already
committed, generated from the raw dataset in `ml-models/` via:

```bash
python scripts/build_ml_data.py
```

You only need to re-run that if the raw dataset or trained model changes.

Run the test suite:

```bash
pip install -r requirements-dev.txt
pytest
```

### Frontend

```bash
cd frontend
npm install
cp .env.example .env   # VITE_API_URL, defaults to http://localhost:8000
npm run dev
```

Run tests / lint:

```bash
npm test
npm run lint
```

### Race previews (local LLM, paid tier)

Under the results, paid users can generate a **race preview**: an LLM agent
calls the XGBRanker and the race data as tools, and every claim it makes is
fact-checked against the data before it's shown (see
[backend/app/llm/agent.py](backend/app/llm/agent.py) and
[backend/app/llm/validate.py](backend/app/llm/validate.py)). Claims that
can't be verified are removed, and each remaining reason shows the data it
rests on, e.g. "Elo 1,628 · highest among picks".

It runs on a **local model via [Ollama](https://ollama.com)**, at no cost,
so it's **off in production** (`LLM_ENABLED` is false by default, and Render
can't reach a local Ollama). To try it locally:

```bash
ollama pull qwen3.5:9b           # then keep Ollama running
```

In `backend/.env`:

```
LLM_ENABLED=true
MONGODB_URI=mongodb://localhost:27017   # a local MongoDB, not the live database
```

Use a local MongoDB for this (e.g. `docker run -p 27017:27017 mongo`), so
demo accounts never land in the live database. Sign up in the app, then make
that account paid:

```bash
mongosh equi_metrics --eval 'db.users.updateOne({email: "you@example.com"}, {$set: {tier: "paid"}})'
```

A preview takes about a minute on a laptop. The offline evals behind the
feature are in `backend/scripts/` (`eval_llm_ranker.py`,
`eval_race_agent.py`, `eval_previews.py`), with results in
[TAKEAWAYS.md](TAKEAWAYS.md).

### Ask the data (text-to-SQL, offline)

A command-line experiment, not part of the app: ask a question in plain
English and a local LLM writes SQL against the held-out races, loaded into
an in-memory [DuckDB](https://duckdb.org). Before anything runs, the query
is parsed with [sqlglot](https://github.com/tobymao/sqlglot) and checked:
one read-only `SELECT`, and only tables and columns that exist (see
[backend/app/llm/sql_check.py](backend/app/llm/sql_check.py)). The database
also has file and network access switched off. A rejected query goes back to
the LLM once with the problem; if it still fails, the answer is a refusal.

```bash
cd backend
pip install -r requirements-dev.txt   # duckdb and sqlglot are dev-only
python -m scripts.ask_data "which trainers win most in Class 1 turf sprints?"
python -m scripts.eval_text_to_sql run --runs 3   # 38-question eval, needs Ollama
```

## Deployment

- **Backend** → Render, via [render.yaml](render.yaml) (`uvicorn app.main:app`).
- **Frontend** → Vercel, via [frontend/vercel.json](frontend/vercel.json).

Both need their respective `.env` variables set in the hosting provider
rather than committed — see each `.env.example` for the full list. A few
things that only surface on the actual first deploy, not in local dev:

- **Vercel's Root Directory must be set to `frontend`** in the project's
  dashboard settings. This repo has both a backend and a frontend at the
  root, so without that setting Vercel builds from the repo root, finds no
  `package.json`, and the build fails outright.
- **Set `VITE_API_URL` in Vercel's Environment Variables UI before the
  first build**, not after. Vite bakes env vars into the build at build
  time, not read at runtime — if it's missing on that first build, the
  deployed frontend silently calls `http://localhost:8000` and every API
  call fails. Changing it later requires a redeploy, not just an env edit.
- **Deploy order matters for CORS**: Render's `FRONTEND_URL` needs to be
  the actual deployed Vercel URL, so deploy the frontend first, then set
  `FRONTEND_URL` on the backend. Vercel preview deployments (per branch/PR)
  get their own unique URL that will never match a single fixed
  `FRONTEND_URL` — set `FRONTEND_PREVIEW_ORIGIN_REGEX` (see
  `backend/.env.example`) if you need previews to be able to call the API too.
- **MongoDB Atlas Network Access must allow Render's traffic.** Render's
  outbound IPs aren't static on the free/starter plan, so Atlas needs a
  `0.0.0.0/0` allowlist entry (or Render's static-IP add-on + a matching
  Atlas entry). `db.py`'s index creation swallows connection errors on
  purpose so a bad allowlist doesn't block startup — which means a
  misconfigured one boots the app "successfully" while every DB-backed
  route quietly fails, so check this first if auth/history don't work
  post-deploy but `/health` and `/simulations/races` do.
- **`requirements.txt` is pinned to exact versions**, generated from a
  known-working environment — if you bump a dependency, re-run the test
  suite before deploying, since Render does a fresh install on every deploy.

## License

[MIT](LICENSE)
