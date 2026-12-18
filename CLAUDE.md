# Equi-Metrics — Instructions for Claude

## Start of a session

1. Read `STATUS.md`. If its "In flight" section is not "Nothing in progress,"
   pick up from there before doing anything else.
2. Check every design change against `DESIGN_LAWS.md`.

## Pausing mid-task

When context is running low (about 90% used) or the user says pause, stop at
the next safe point and update `STATUS.md` → "In flight": what's done, what's
half-finished (with file paths), and the exact next step — specific enough
that a fresh session with no memory of this one can continue. Then update its
"Last updated" line and `STATUS_COMMIT` marker.

## Commands

- Backend run: `cd backend && source .venv/bin/activate && uvicorn app.main:app --reload`
- Backend tests: `cd backend && pytest`
- Frontend run: `cd frontend && npm run dev`
- Frontend tests / lint / build: `npm test`, `npm run lint`, `npm run build` (Node 20+; CI uses Node 24)
- Rebuild model data: `cd backend && python scripts/build_ml_data.py`
- Evals (from `backend/`): `python -m scripts.eval_ranker` (no LLM); `eval_llm_ranker`, `eval_race_agent`, `eval_previews`, `eval_text_to_sql` need a running Ollama

## Conventions

- One branch per phase or fix, merged to `main` by PR; CI (`.github/workflows/ci.yml`) must stay green.
- Test-first; tests never call a real LLM (use the fake client and fake Mongo in `backend/tests/fakes.py`).
- Predictions come only from `app/ml/registry.py`; the LLM never ranks horses.
- Never send result columns or RPR/TSR to an LLM (`app/llm/race_card.py`).
- Pin backend dependencies to exact versions in `requirements.txt`.
- Record measured numbers in `TAKEAWAYS.md`; use a local MongoDB, never the live one, for demos.
- Deploys, Stripe config and API keys are human-only.

## Repo kit

This repo uses the standard doc set from the repo kit. Each file answers one
question — put things in the file that owns them:

| File | Question |
|---|---|
| `README.md` | What is this and how do I run it? |
| `DESIGN.md` | How is this project built? |
| `DESIGN_LAWS.md` | What rules does every project follow? (shared — don't edit here) |
| `ROADMAP.md` | What are we going to build? |
| `STATUS.md` | Where are we right now? (incl. "In flight" when paused mid-task) |
| `TAKEAWAYS.md` | What did we learn? |
| `RESUME.md` | How do I describe this on a resume? (bullets only) |

`DESIGN_LAWS.md` is the same file in every personal repo; change it in the
Obsidian vault (`Second Brain/_Templates/Repo Kit/templates/`) and run
`repo-kit sync`.
