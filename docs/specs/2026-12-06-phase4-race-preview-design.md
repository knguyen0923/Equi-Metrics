# Phase 4 — Race Preview in the App: Design

**Date:** 2026-12-06
**Roadmap:** `ROADMAP.md`, Phase 4
**Depends on:** Phases 2–3 (on `main`): `app/llm/agent.py`, `app/llm/validate.py`, `app/llm/client.py`

## Goal

Paid users can generate a fact-checked race preview from the simulation results page: the model's top picks with reasons, each showing the data it rests on.

## Decisions (agreed with Ken, 2026-12-06)

- **$0: local-only with Ollama.** Ken doesn't want to pay for a hosted model, and Render can't reach a local Ollama. The feature is built end to end against Ollama and demoed locally; `LLM_ENABLED` stays off in production, so the live site is unchanged. The Bedrock client (Phases 0/2) remains a config switch for later. This changes the roadmap's "done when" from "paid users see previews on the live site" to "works end to end locally, live site unaffected".
- **Spend cap deferred.** With Ollama every request costs $0. Tokens, latency and an estimated cost are logged per request (cost uses per-million-token prices from settings, $0 by default); a hard monthly cap is needed only when a paid backend is switched on, and is left for that change.
- **The panel shows verified reasons only**, plus a summary built from the model ranking. The LLM's own free-text summary is never shown (Phase 3: it can make unchecked causal claims).
- **On demand, fixed question.** A "Generate race preview" button under the results (previews take ~40–60 s locally); the standard preview question, no free-text input.
- Delivery as before: branch `phase-4-race-preview`, merged into local `main`, pushed as a branch with a PR; Ken merges.

## Components

### 1. Settings and client (`app/config.py`, `app/llm/client.py`)

New settings: `ollama_num_ctx` (16384; Ollama's 4096 default truncates the agent prompt), `ollama_num_predict` (1536), `llm_price_input_per_mtok` / `llm_price_output_per_mtok` (0.0). `llm_timeout_seconds` default rises from 60 to 120 (a cold local model can exceed 60 s). `build_client` passes the Ollama options.

### 2. Evidence strings (`app/llm/evidence.py`)

`evidence(reason) -> str` turns a verified reason into the short data label the panel shows, e.g. `Elo 1,642 · highest in field`, `Jockey win rate 18.5% · 2nd among picks`, `Going Soft`. Field labels for every `CITABLE_FIELDS` entry; rates as percentages, ratings with thousands separators, missing values as `n/a`; comparisons as `highest/lowest in field|among picks` or `Nth in field|among picks`.

### 3. Endpoints (`app/routers/simulations.py`)

- `GET /simulations/preview/available` → `{"enabled": bool}` (public), so the frontend hides the panel when the feature is off.
- `POST /simulations/preview`, body = `CustomRaceRequest` (same as `custom-run`):
  - dependency order: feature flag (404 when `LLM_ENABLED` is off, before auth) → `require_tier("paid")` (401 / 403) → `get_llm_client`;
  - rate limit `5/minute` with the shared `slowapi` limiter;
  - runs `run_agent` in a threadpool (the client is sync); an invalid field is a 400 via the app's `ValueError` handler;
  - logs status, steps, tokens, latency and estimated cost;
  - response `RacePreviewResponse { status: "verified" | "partial" | "unavailable", picks: [{ horse, modelRank, reasons: [{ claim, field, evidence }] }], summary, message }`. `summary` is always the deterministic ranking summary. A fallback becomes `status: "unavailable"` with no picks and a message; the model ranking is already on the page.
- `get_llm_client()` builds the client from settings once (cached); tests override it with `FakeLLMClient`.

### 4. Frontend

- `api.previewAvailable()`, `api.generatePreview(payload)`.
- `components/RacePreview.jsx` (props: `request`, `user`): hidden when the feature is unavailable or no simulation has run; free/anonymous users see a short upgrade note linking to Account; paid users get the button, a loading note, then the preview: a "Verified" or "Partially verified" label (with a line explaining removed claims), each pick with its model rank and reasons (claim + evidence chip), and the ranking summary. `unavailable` and errors show a message. The preview resets when a new simulation runs.
- `SimulationSetup.jsx` keeps the last successful request and renders `<RacePreview>` under the results.
- Styles in `index.css` using the existing variables.

### 5. Docs

README: what race previews are, that they are off in production, and how to demo locally (Ollama running, `LLM_ENABLED=true`, a paid user). The local `.env` points at the Atlas database, so the README says to use a local MongoDB for demos rather than creating test users in the live database.

## Testing

- Backend (`tests/test_preview_router.py`): availability reflects the flag; flag off → 404 even unauthenticated; anonymous → 401; free user → 403; paid user + scripted fake LLM → 200 `verified` with evidence strings and the ranking summary; a fake LLM whose preview fails validation twice → `partial` with only verified reasons (and `unavailable` when nothing verifies); an LLM error → `unavailable`; an invalid field → 400; the 6th request in a minute → 429; the log line carries tokens and cost. `tests/test_evidence.py` for formatting. `test_llm_config.py` for the new client options.
- Frontend (`RacePreview.test.jsx`, vitest + Testing Library, mocked `api`): hidden when unavailable; upgrade note for free and anonymous users; paid user clicks → verified preview with evidence chips; partial label; unavailable message; API error message. `SimulationSetup.test.jsx` mock gains the new API methods.
- Live check: one in-process request against real Ollama with the fake database (never Atlas).

## Out of scope

Production deploy, hosted models and the spend cap (deferred with the paid backend), saving previews to History, free-text questions.

## Done when

A paid user can generate a verified preview end to end locally, all backend and frontend tests pass in CI, and the live site is unaffected (flag off).
