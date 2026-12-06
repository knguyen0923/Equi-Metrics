# Phase 2 — Race Analyst Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** An agent that explains XGBRanker's ranking of a custom field by calling the model and the data as tools, returning a schema-checked `RacePreview`.

**Architecture:** The LLM clients gain a provider-neutral `chat(system, messages, tools)` with native tool calling. `app/llm/tools.py` wraps the registry and the race data behind validated argument models. `app/llm/agent.py` runs a hand-rolled loop (step limit, one retry per failed tool, one repair of the final JSON, fallback to the bare model ranking). `scripts/eval_race_agent.py` measures it live on local Ollama.

**Tech Stack:** Python 3.13, pydantic, pandas, httpx, boto3 (stubbed in tests), local Ollama `qwen3.5:9b`.

**Spec:** `docs/specs/2026-12-06-phase2-race-agent-design.md`

## Global Constraints

- Work from `backend/` with `.venv/bin/python`. Baseline before this plan: **175 tests pass**. Existing tests stay green and unchanged.
- Branch `phase-2-race-agent`; commit locally, **no Co-Authored-By trailer**. Never push to `main`.
- CI never calls a real LLM; tests use `FakeLLMClient`, `httpx.MockTransport` and a stub Bedrock client.
- Nothing returned by a tool or citable in a reason may be in `race_card.FORBIDDEN_COLUMNS` (RPR/TSR stay banned).
- `complete()` behavior on every client is unchanged.
- Nothing in `app/main.py` or any router imports the new code (routes are Phase 4).
- No new dependencies.

## File Structure

- Modify `backend/app/llm/client.py` — `ToolSpec`, `ToolCall`, `ChatResponse`, `chat()` on Ollama/Bedrock/Resilient clients.
- Modify `backend/tests/fakes.py` — `FakeLLMClient.chat`.
- Modify `backend/app/ml/registry.py` — public `races_frame()` accessor.
- Create `backend/app/llm/tools.py` — argument models, four tools, `CITABLE_FIELDS`, `TOOL_SPECS`, `execute`.
- Create `backend/app/llm/agent.py` — `RacePreview` schema, `check_preview`, `run_agent`, `AgentResult`.
- Create `backend/scripts/eval_race_agent.py` — seeded fields, resumable runner, report.
- Tests: extend `tests/test_llm_ollama.py`, `tests/test_llm_bedrock.py`, `tests/test_llm_resilience.py`; create `tests/test_llm_tools.py`, `tests/test_llm_agent.py`, `tests/test_eval_race_agent.py`.
- Modify `TAKEAWAYS.md`, `ROADMAP.md`.

---

### Task 1: Tool-calling `chat()` on the clients

**Interfaces:**
- Produces in `app/llm/client.py`:
  - `ToolSpec(name: str, description: str, parameters: dict)` frozen dataclass
  - `ToolCall(id: str, name: str, arguments: dict)` frozen dataclass
  - `ChatResponse(text: str, tool_calls: tuple[ToolCall, ...], input_tokens: int, output_tokens: int, latency_s: float)` frozen dataclass
  - `OllamaClient.chat`, `BedrockClient.chat`, `ResilientClient.chat`: `(system: str, messages: list[dict], tools: list[ToolSpec]) -> ChatResponse`
  - `FakeLLMClient.chat` (tests/fakes.py): script items `str | ChatResponse | ToolCall | list[ToolCall] | BaseException | Callable[[list[dict]], item]`; records `chat_calls: list[tuple[str, list[dict], list[ToolSpec]]]`.

- [ ] Failing tests, Ollama: body has `tools=[{"type": "function", "function": {name, description, parameters}}]`, `think: False`, the system message first; assistant tool calls serialize as `{"function": {"name", "arguments"}}`; tool results as `{"role": "tool", "content", "tool_name"}`; a reply with `tool_calls` (dict and JSON-string arguments) parses into `ToolCall`s with generated ids `call_0..`; unparseable string arguments become `{"_unparsed": raw}`; 5xx → `TransientLLMError`, 4xx → `LLMError`.
- [ ] Failing tests, Bedrock: `toolConfig` present only when tools are given; assistant tool calls become `toolUse` blocks; consecutive tool messages merge into one user message of `toolResult` blocks; `toolUse` blocks in the reply parse into `ToolCall`s; throttling → `TransientLLMError`.
- [ ] Failing tests, Resilient: `chat` retries one transient error, raises `CircuitOpenError` when open.
- [ ] Implement: shared `_post` (Ollama) / `_converse` (Bedrock) / `_call_with_retries` (Resilient) helpers so `complete` and `chat` share error mapping and retries; `FakeLLMClient.chat`.
- [ ] Full suite green; commit `Add tool-calling chat to the LLM clients`.

### Task 2: Tools over the registry and race data

**Interfaces:**
- Consumes: `registry.predict_custom`, `registry.search_horses`, `registry.get_race_context_options`, `race_card.build_race_card`, `RUNNER_COLUMNS`, `RACE_COLUMNS`, `FORBIDDEN_COLUMNS`.
- Produces in `app/ml/registry.py`: `races_frame() -> pd.DataFrame`.
- Produces in `app/llm/tools.py`:
  - `class ToolError(Exception)`
  - `PROFILE_FIELDS: tuple[str, ...]`, `CONTEXT_FIELDS: tuple[str, ...]`, `CITABLE_FIELDS: frozenset[str]`
  - `TOOL_SPECS: list[ToolSpec]` (names `predict_field`, `get_race_card`, `horse_profile`, `jockey_trainer_stats`)
  - `execute(name: str, arguments: dict) -> dict` (raises `ToolError`)
  - `predict_field` result: `{"context": {...}, "ranking": [{"model_rank", "horse", "profile_id", "win_probability", **profile_fields}]}`

- [ ] Failing tests: `predict_field` returns every horse ranked 1..n with profile ids that round-trip; an unknown course / extra key / 2 horses / duplicate ids / unknown id each raise `ToolError` with a readable message; `get_race_card` returns card text for a real `race_key` and errors for an unknown one; `horse_profile` finds a known horse by substring and errors on no match; `jockey_trainer_stats` returns rides/wins/rate for a known jockey, applies the surface filter, rejects a bad surface, and suggests close names on no match; no tool output (recursively) has a key in `FORBIDDEN_COLUMNS`; `CITABLE_FIELDS & FORBIDDEN_COLUMNS` is empty; no `TOOL_SPECS` schema contains `$ref`; unknown tool name raises `ToolError`; NaN values serialize as `None`.
- [ ] Implement as in the spec. Errors from pydantic are flattened to `"<loc>: <msg>"` lines.
- [ ] Full suite green; commit `Add validated agent tools over the model and race data`.

### Task 3: Agent loop and `RacePreview`

**Interfaces:**
- Consumes: `ChatResponse`, `ToolCall`, `LLMError` (Task 1); `TOOL_SPECS`, `execute`, `ToolError`, `CITABLE_FIELDS` (Task 2); `ranking._extract_json_object`.
- Produces in `app/llm/agent.py`:
  - `Reason`, `Pick`, `RacePreview` pydantic models (spec schema)
  - `check_preview(preview: RacePreview, ranking: list[dict] | None) -> tuple[RacePreview, list[str]]` (normalized preview, errors)
  - `AgentResult` dataclass: `status`, `preview`, `model_ranking`, `fallback_reason`, `steps`, `tool_calls: list[dict]`, `repaired: bool`, `input_tokens`, `output_tokens`, `latency_s`
  - `run_agent(client, context: dict, profile_ids: list[int], question: str | None = None, max_steps: int = 8, execute_tool=execute) -> AgentResult`

- [ ] Failing tests (scripted `FakeLLMClient`): correct sequence (`predict_field` → final JSON) gives `status == "ok"`, the prompt contains the profile ids and horse names, and tools were offered; bad argument then fixed retry still ends ok with one failed tool call logged; `horse_profile` failing twice is disabled (third call not executed) and the run can still finish ok; `predict_field` failing twice → fallback with the model ranking; step limit → fallback `"step limit"`; malformed final JSON then valid → ok with `repaired`; malformed twice → fallback; final answer before `predict_field` → repair message names it; `predict_field` for a different field doesn't count; wrong `model_rank`, invented horse, forbidden field, unknown field each produce a specific error; a name without its country suffix is normalized; `TransientLLMError` from the client → fallback with ranking.
- [ ] Failing test, "any builder field": a callable fake that reads the real `predict_field` output from the messages and answers with the top 3 and real field values yields `status == "ok"` for 25 seeded random fields including sizes 3 and 40.
- [ ] Implement as in the spec.
- [ ] Full suite green; commit `Add race analyst agent loop with RacePreview output`.

### Task 4: Live eval script

**Interfaces:**
- Consumes: `run_agent`, `OllamaClient`, `ResilientClient`, `registry`.
- Produces: `python -m scripts.eval_race_agent run [--fields 30] [--seed 42] [--model qwen3.5:9b] [--out results/phase2.jsonl]` and `report [--out ...]`; helpers `sample_fields(n, seed) -> list[tuple[str, dict, list[int]]]`, `summarize(rows) -> dict`.

- [ ] Failing tests: `sample_fields` is deterministic per seed, sizes in 5..12, region matches the course, ids unique; run with a fake client writes one row per field and resumes without re-calling; `summarize` computes valid rate, fallback reasons, repair rate, tool error rate, mean steps, p50/p95 latency on hand-made rows.
- [ ] Implement; full suite green; commit `Add live eval for the race analyst agent`.

### Task 5: Live run and write-up (needs Ollama running)

- [ ] Run `eval_race_agent run` (30 fields), then `report`.
- [ ] Write the numbers and what they show into `TAKEAWAYS.md`; tick Phase 2 in `ROADMAP.md`, update its status line and resume bullet.
- [ ] Final review of the branch diff, full suite green, commit, merge into local `main`, push the branch (not `main`) and open a PR.
