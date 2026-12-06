# Phase 4 — Race Preview in the App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Paid users generate a fact-checked race preview from the results page, running locally on Ollama; production stays unchanged.

**Architecture:** Two endpoints on the simulations router (availability, preview) gated by the `LLM_ENABLED` flag, `require_tier("paid")` and a rate limit, running Phase 3's validated agent in a threadpool and returning verified reasons with display-ready evidence strings. A `RacePreview` React component renders under the results.

**Tech Stack:** FastAPI, slowapi, pydantic, Phase 2–3 agent/validator, local Ollama `qwen3.5:9b`; React, Vitest, Testing Library.

**Spec:** `docs/specs/2026-12-06-phase4-race-preview-design.md`

## Global Constraints

- Baseline: **270 backend tests**, **75 frontend tests** pass. Existing tests stay green; existing endpoints unchanged.
- Branch `phase-4-race-preview`; commit locally, **no Co-Authored-By trailer**. Never push to `main`.
- CI never calls a real LLM. Live checks use the fake database, never the Atlas `MONGODB_URI` in `backend/.env`.
- `LLM_ENABLED` stays off by default; nothing paid is introduced. No new dependencies.
- Only verified reasons and the deterministic ranking summary reach the frontend.

## File Structure

- Modify `backend/app/config.py`, `backend/app/llm/client.py` — Ollama options, prices, timeout.
- Create `backend/app/llm/evidence.py`.
- Modify `backend/app/models/simulation.py` — preview response models.
- Modify `backend/app/routers/simulations.py` — endpoints, `get_llm_client`.
- Tests: create `backend/tests/test_evidence.py`, `backend/tests/test_preview_router.py`; extend `backend/tests/test_llm_config.py`.
- Modify `frontend/src/lib/api.js`, `frontend/src/pages/SimulationSetup.jsx`, `frontend/src/index.css`; create `frontend/src/components/RacePreview.jsx`, `frontend/src/components/RacePreview.test.jsx`; update `frontend/src/pages/SimulationSetup.test.jsx`.
- Modify `README.md`, `TAKEAWAYS.md`, `ROADMAP.md`.

---

### Task 1: Settings, client options, evidence strings

**Interfaces:**
- Produces: settings `ollama_num_ctx: int = 16384`, `ollama_num_predict: int = 1536`, `llm_price_input_per_mtok: float = 0.0`, `llm_price_output_per_mtok: float = 0.0`, `llm_timeout_seconds: float = 120.0`; `evidence(reason: Reason) -> str` in `app/llm/evidence.py`.

- [ ] Failing tests: `build_client` passes `num_ctx`/`num_predict` to Ollama; defaults as above. `evidence`: Elo with thousands separator and "highest in field"; jockey win rate as a percentage with "2nd among picks"; win probability `51%`; context field `Going Soft`; missing value `n/a`; every `CITABLE_FIELDS` entry has a label.
- [ ] Implement; backend suite green; commit `Add Ollama options, LLM prices and preview evidence labels`.

### Task 2: Preview endpoints

**Interfaces:**
- Consumes: `run_agent`, `ranking_summary`, `evidence`, `require_tier`, `limiter`, `build_client`.
- Produces: `GET /simulations/preview/available -> {"enabled": bool}`; `POST /simulations/preview -> RacePreviewResponse`; `get_llm_client()` dependency in `app/routers/simulations.py`; models `PreviewReason{claim, field, evidence}`, `PreviewPick{horse, modelRank, reasons}`, `RacePreviewResponse{status, picks, summary, message}`.

- [ ] Failing tests (`test_preview_router.py`) as listed in the spec's Testing section.
- [ ] Implement; backend suite green; commit `Add paid-tier race preview endpoint behind LLM_ENABLED`.

### Task 3: Frontend panel

**Interfaces:**
- Consumes: the two endpoints.
- Produces: `api.previewAvailable()`, `api.generatePreview(payload)`; `<RacePreview request user />`.

- [ ] Failing tests (`RacePreview.test.jsx`) as listed in the spec; update the `SimulationSetup.test.jsx` api mock.
- [ ] Implement component, wiring and styles; `npm run lint`, `npm test -- --run`, `npm run build` green (Node 24 via nvm); commit `Add race preview panel to the simulation page`.

### Task 4: Live check, docs, review, delivery

- [ ] In-process live request against Ollama with the fake database; record status, latency and what the response looks like.
- [ ] README section; independent review of the branch; fix real findings test-first.
- [ ] `TAKEAWAYS.md` and `ROADMAP.md` (ticks, status, the changed "done when"); merge into local `main`; push the branch and open a PR.
