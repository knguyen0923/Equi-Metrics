# Phase 2 — Race Analyst Agent with Model-as-Tool: Design

**Date:** 2026-12-06
**Roadmap:** `ROADMAP.md`, Phase 2
**Depends on:** Phase 0/1 (merged): `app/llm/client.py`, `app/llm/race_card.py`, `app/llm/ranking.py`, `app/ml/registry.py`

## Goal

An agent that answers a question about a race by calling XGBRanker and the data as tools, and returns a schema-checked `RacePreview` whose every reason names the data field it relies on. The model stays the source of truth: the agent explains the model's ranking, it never makes its own.

## Decisions (agreed with Ken, 2026-12-06)

- **RPR/TSR stay banned.** Tools never return `runner_rpr`, `runner_tsr` or anything else in `race_card.FORBIDDEN_COLUMNS`, and a reason citing one is rejected. Known cost: XGBRanker leans on those ratings, so explanations can underplay what actually drives a ranking. Stated in TAKEAWAYS.
- **Native tool calling in a hand-rolled loop**, the same shape as PikaRAG's default `/analyze` engine (PikaRAG measured no gain from LangGraph). No new dependency.
- **Live eval:** ~30 seeded custom fields on local `qwen3.5:9b` after the tests pass; numbers go into `TAKEAWAYS.md`.
- **Delivery:** branch `phase-2-race-agent`, merged into local `main`, then pushed to a non-main branch with a PR so CI runs. Ken merges (that deploys).

## Components

### 1. Tool-calling chat on the clients (`app/llm/client.py`)

Provider-neutral types:

- `ToolSpec(name, description, parameters)` — `parameters` is a JSON schema with no `$ref`.
- `ToolCall(id, name, arguments: dict)`.
- `ChatResponse(text, tool_calls: tuple[ToolCall, ...], input_tokens, output_tokens, latency_s)`.
- Messages are plain dicts: `{"role": "user", "content"}`, `{"role": "assistant", "content", "tool_calls": [ToolCall]}`, `{"role": "tool", "tool_call_id", "name", "content"}`.

`chat(system, messages, tools) -> ChatResponse` on:

- `OllamaClient`: `/api/chat` with `tools: [{"type": "function", "function": {...}}]`, tool results sent as `{"role": "tool", "content", "tool_name"}`. Arguments arriving as a JSON string are parsed; unparseable arguments become `{"_unparsed": raw}` so tool validation rejects them as a bad argument. Missing call ids are generated (`call_0`, ...). Same error mapping as `complete()` (shared helper).
- `BedrockClient`: Converse with `toolConfig.tools[].toolSpec.inputSchema.json`; assistant tool calls become `toolUse` blocks; consecutive tool results are merged into one user message of `toolResult` blocks. Same error mapping as `complete()` (shared helper).
- `ResilientClient`: same retry + circuit breaker as `complete()` (shared helper).
- `FakeLLMClient` (tests): script items may also be a `ChatResponse`, a `ToolCall` or list of them, or a callable `(messages) -> item` so a test can build an answer from real tool output.

`complete()` and its behavior are unchanged.

### 2. Tools (`app/llm/tools.py`)

Thin wrappers over `app/ml/registry.py` and `test_races.csv`, each with a Pydantic argument model (`extra="forbid"`). Category arguments are checked against `registry.get_race_context_options()` so a bad value gets a readable error instead of a silent all-zero one-hot.

| Tool | Arguments | Returns |
|---|---|---|
| `predict_field` | `context {course, going, race_class, region, surface, distance_category}`, `profile_ids` (3–40, unique) | the model's full ranking: `model_rank`, `horse`, `profile_id`, `win_probability`, plus each horse's profile fields |
| `get_race_card` | `race_key` | the historical race's card text from `build_race_card` |
| `horse_profile` | `name` (substring, case-insensitive) | up to 5 matching horses with their profile fields |
| `jockey_trainer_stats` | `name`, optional `surface`, `distance_category` | rides/runs, wins and win rate as jockey and as trainer over `test_races.csv` |

Profile fields are the race card's runner columns minus `horse_elo_rank` and `horse_elo_vs_race_avg`, which describe the horse's *original* race and are stale in a custom field. NaN and the data's "no value" markers (`runner_or` / `runner_sp_dec` ≤ 0) become `null`.

`CITABLE_FIELDS` = profile fields + the race context keys exactly as `predict_field` returns them (`course`, `going`, `race_class`, `region`, `surface`, `distance_category`) + tool-computed fields (`model_rank`, `win_probability`, `jockey_rides`, `jockey_wins`, `jockey_win_rate`, `trainer_runs`, `trainer_wins`, `trainer_win_rate`). It is disjoint from `FORBIDDEN_COLUMNS` (tested).

`execute(name, arguments) -> dict` raises `ToolError` for an unknown tool, invalid arguments, or a `ValueError` from the registry (e.g. an unknown profile id). Tool specs are generated from the argument models with `$ref`s inlined.

Limitation: `jockey_trainer_stats` counts wins across all of `test_races.csv`, so for a question about one historical race the stats include that race's own result. Custom fields (the target of this phase and Phase 4) are unaffected.

### 3. Agent (`app/llm/agent.py`)

Output schema:

```
Reason     { claim: str, field: str, value: str | number | bool | null }
Pick       { horse: str, model_rank: int >= 1, reasons: [Reason] (>= 1) }
RacePreview{ picks: [Pick] (1-3), summary: str }
```

`run_agent(client, context, profile_ids, question=None, max_steps=8) -> AgentResult`:

1. The first user message holds the question (default: who does the model favor and why), the context, and the field's profile ids with horse names, and instructs the LLM to call `predict_field` with exactly that context and those ids first, explain with tool results only, then reply with `RacePreview` JSON only.
2. Each step is one `chat` call. Tool calls run in order; results go back as JSON.
3. **Tool failures:** the error goes back to the LLM with a hint to fix the arguments (one retry). A tool that fails again in a later turn (after the LLM has seen its error) is disabled; two bad calls in the same turn count as one failure; later calls to it return a "disabled" error without running. If `predict_field` is disabled the agent falls back immediately.
4. **Final answer** (a reply with no tool calls) is parsed with Phase 1's JSON extraction and checked:
   - `predict_field` must have succeeded for *this* field (same context and profile id set);
   - each pick's horse is in the field (an exact name, or the name without its country suffix when that is unambiguous; normalized to the full name), with no duplicates;
   - each `model_rank` equals the model's rank for that horse;
   - each reason's `field` is in `CITABLE_FIELDS` (a forbidden field gets a specific message).
   Values are not checked here; that is Phase 3. On failure the errors go back once for a repair; a second failure falls back, as does a failure on the last step (no step left to repair).
5. **Fallback** (step limit, second invalid answer, `predict_field` disabled, or an `LLMError` from the client, labelled "LLM unavailable" for transient/circuit-open errors and "LLM error" for permanent ones; the eval retries only the former on resume): no LLM text; the result carries the model's ranking (from the last matching `predict_field` call, or a direct call) and the reason.

`AgentResult`: `status` (`"ok"` | `"fallback"`), `preview`, `model_ranking`, `fallback_reason`, `steps`, `tool_calls` (name, arguments, ok, error), `repaired`, token totals, `latency_s`.

### 4. Live eval (`scripts/eval_race_agent.py`)

Seeded random custom fields (seed 42): a context drawn from the race context options (region taken from the course), 5–12 distinct horses. One agent run per field on local Ollama, appended to JSONL and resumable. Report: valid-preview rate, fallback rate by reason, repair rate, tool-call error rate, mean steps, latency p50/p95, mean tokens.

## Testing

Test-first, CI never calls a real LLM:

- Clients: Ollama and Bedrock request bodies for tools, tool calls and tool results; response parsing (tool calls, string arguments, bad arguments, missing ids); `ResilientClient.chat` retries and breaker.
- Tools: each tool's happy path and bad arguments; outputs never contain a forbidden column; `CITABLE_FIELDS` ∩ `FORBIDDEN_COLUMNS` is empty; specs have no `$ref`.
- Agent with `FakeLLMClient` (the roadmap's five cases): a correct tool sequence; a bad tool argument then a fixed retry; a tool error twice (disabled, and fallback when it is `predict_field`); hitting the step limit; malformed final JSON (repaired, and fallback when the repair also fails). Plus: wrong `model_rank`, invented horse, forbidden field, country-suffix normalization, `LLMError` → fallback.
- "Any field the builder can create": a fake LLM that answers from the real `predict_field` output produces a valid `RacePreview` for 25 seeded random fields, including 3-horse and 40-horse fields.

## Out of scope

API routes and UI (Phase 4), value fact-checking (Phase 3), hosted-model runs (need credentials), prompt tuning beyond one prompt.

## Done when

The agent produces a valid `RacePreview` for any field the custom race builder can create (fake-LLM test above), all agent tests run in CI, and the live-eval numbers are in `TAKEAWAYS.md`.
