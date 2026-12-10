# Equi-Metrics — Status

Where this project stands right now. Read this first after `/clear`. It is a
snapshot: re-verify against the repo (`git log`, `git status`, tests) if it's
been a while. Plans live in `ROADMAP.md`, lessons in `TAKEAWAYS.md`.

<!-- STATUS_COMMIT: 2fac89f -->

## In flight

Nothing in progress.

<!-- When a session pauses mid-task, replace the line above with: what's done,
what's half-finished (with file paths), and the exact next step. Reset it to
"Nothing in progress." once that work is finished. -->

## Current state

- App: accounts, custom race builder with XGBRanker inference, run history,
  stats and a Stripe paid tier. All `ROADMAP.md` phases (0–5) are merged to
  `main`.
- Live check on 2026-12-10: the frontend (equi-metrics.vercel.app) loads, but
  the API (equi-metrics-api.onrender.com) returns 503 "This service has been
  suspended", so the live app can't run predictions right now.
  <!-- TODO(owner): why the Render service is suspended, and whether to resume it. -->
- Race previews (LLM agent + fact-checking validator) work locally with
  Ollama for paid users; `LLM_ENABLED` is off in production.
- Text-to-SQL is an offline CLI and eval (`backend/scripts/ask_data.py`).
- Tests on 2026-12-10: backend 447 passed (`pytest`), frontend 117 passed
  (`vitest`, needs Node 20+; CI uses Node 24).
- Known issue: the training data's row-alignment bug is documented, not
  fixed (`docs/data-alignment-bug.md`), so model metrics were measured on
  mixed race groups.

## Next

- Fix the data-alignment bug: rebuild from the raw `racingapidata.csv`,
  recompute Elo, pedigree joins and ranks, retrain XGBRanker without
  RPR/TSR, rebuild `app/ml/data/`, and re-run `scripts/eval_ranker.py`
  (plan in `docs/data-alignment-bug.md`).
- Rotate the Racing API key that was in the notebook's git history.
  <!-- TODO(owner): confirm whether this has been done. -->
- Before turning previews on publicly: a hosted LLM backend, a monthly spend
  cap, and per-user (not per-IP) rate limits.
- README intro still says you can "pick a real historical race"; Real Race
  mode was removed (commit `20a6937`), so that line is out of date.

## Last updated

2026-12-10
