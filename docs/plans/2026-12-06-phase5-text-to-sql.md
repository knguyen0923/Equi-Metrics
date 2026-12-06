# Phase 5 — Text-to-SQL "Ask the Data" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** A local LLM answers questions about the held-out races by writing SQL that is schema-checked and read-only before it runs, with an eval of accuracy, invalid-SQL catching and refusals.

**Architecture:** An in-memory DuckDB (`runners` table from `test_races.csv`, external access off), a `sqlglot`-based checker against `information_schema`, and a one-call-plus-one-retry agent on the existing `complete()` client. Offline: a CLI and an eval script; no app endpoint.

**Tech Stack:** DuckDB 2.0.1, sqlglot 30.38.0 (dev requirements only), local Ollama `qwen3.5:9b`, pytest.

**Spec:** `docs/specs/2026-12-06-phase5-text-to-sql-design.md`

## Global Constraints

- Baseline: **302 backend tests**, **86 frontend tests** pass; existing tests stay green.
- `duckdb==2.0.1` and `sqlglot==30.38.0` in `backend/requirements-dev.txt` only; `requirements.txt` unchanged; nothing under `app/` that the app imports at startup uses them.
- Branch `phase-5-text-to-sql`; commit locally, **no Co-Authored-By trailer**. Never push to `main`.
- CI never calls a real LLM. $0: local Ollama only.

## File Structure

- Create `backend/app/llm/sql_db.py`, `backend/app/llm/sql_check.py`, `backend/app/llm/ask_data.py`.
- Create `backend/scripts/ask_data.py`, `backend/scripts/eval_text_to_sql.py`, `backend/scripts/text_to_sql_questions.json`.
- Tests: `backend/tests/test_sql_db.py`, `test_sql_check.py`, `test_ask_data.py`, `test_eval_text_to_sql.py`.
- Modify `backend/requirements-dev.txt`, `README.md`, `TAKEAWAYS.md`, `ROADMAP.md`.

---

### Task 1: Database and query check

**Interfaces:**
- Produces: `open_database(csv_path=...) -> DuckDBPyConnection`, `schema(conn) -> dict[str, dict[str, str]]`, `run_query(conn, sql, max_rows=200, timeout_s=10.0) -> QueryResult(columns, rows, truncated)`; `check_sql(sql: str, schema: dict) -> list[str]`; `PLANTED_INVALID: list[tuple[str, str]]` (label, sql) in `sql_check.py`.

- [ ] Failing tests: table loads with 16,016 rows; `read_csv`/`ATTACH`/`COPY` fail at the database level; timeout interrupts; row cap truncates. Check: valid queries pass (aggregate, CTE, UNION, alias in ORDER BY, window function, qualified columns); each `PLANTED_INVALID` query is caught with a message naming it.
- [ ] Implement; add the dev requirements; suite green; commit `Add a read-only DuckDB of the race data and a schema check for SQL`.

### Task 2: Agent and CLI

**Interfaces:**
- Consumes: Task 1.
- Produces: `ask(client, conn, question, schema=None) -> AskResult`; `Attempt`; `SYSTEM_PROMPT`; `scripts/ask_data.py`.

- [ ] Failing tests with `FakeLLMClient` (see spec Testing).
- [ ] Implement; commit `Add the text-to-SQL agent with one checked retry`.

### Task 3: Eval set and eval script

**Interfaces:**
- Consumes: Tasks 1–2.
- Produces: `results_match(reference, generated, ordered) -> bool`, `run_all`, `summarize`, `format_report` in `scripts/eval_text_to_sql.py`; `text_to_sql_questions.json`.

- [ ] Failing tests: matching rules, every reference query passes the check and returns rows, summary maths on synthetic records.
- [ ] Write the 38 questions; implement; commit `Add the text-to-SQL eval set and script`.

### Task 4: Live eval, review, docs, delivery

- [ ] Live eval on Ollama; record metrics.
- [ ] Independent review of the branch; fix real findings test-first.
- [ ] README, `TAKEAWAYS.md`, `ROADMAP.md`; merge into local `main`; push the branch and open a PR.
