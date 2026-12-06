# Phase 5 — Text-to-SQL "Ask the Data": Design

**Date:** 2026-12-06
**Roadmap:** `ROADMAP.md`, Phase 5 (optional)
**Depends on:** `app/llm/client.py` (Phase 0), the held-out races in `app/ml/data/test_races.csv`

## Goal

A local LLM answers questions about the race data by writing SQL. Every query is checked against the real schema and limited to reads before it runs, and an eval measures how often the answers are right, how many invalid queries the check catches, and how often it refuses.

## Decisions (agreed with Ken, 2026-12-06)

- **Offline only.** A module, a small CLI and an eval script. No app endpoint. `duckdb` and `sqlglot` go in `requirements-dev.txt`, so the Render deploy is unchanged and CI still runs the tests.
- **Eval set: 30 answerable questions + 8 that should be refused.** The 8 are write requests (delete/drop/update), questions needing data the table doesn't have (prize money, weather, results of future races) and an off-topic one. Refusing those is correct; refusing one of the 30 is a miss.
- **$0:** local Ollama `qwen3.5:9b`, as in Phases 1–4.
- Delivery as before: branch `phase-5-text-to-sql`, independent review, merged into local `main`, pushed as a branch with a PR; Ken merges.

## Components

### 1. Database (`app/llm/sql_db.py`)

`open_database(csv_path=TEST_RACES_CSV) -> duckdb.DuckDBPyConnection`: an in-memory DuckDB with one table, `runners`, loaded from `test_races.csv` (16,016 runners in 1,770 races, 21 Mar–26 May 2026). After loading, it turns off external access (`SET enable_external_access = false`) and locks the configuration, so even a query that slipped past the check couldn't read files, attach databases or install extensions. `schema(conn) -> dict[str, dict[str, str]]` reads `information_schema.columns` (table → column → type). `run_query(conn, sql, max_rows=200, timeout_s=10)` runs a query, interrupting it after the timeout, and returns `(columns, rows, truncated)`.

### 2. Query check (`app/llm/sql_check.py`)

`check_sql(sql, schema) -> list[str]` returns problems (empty means safe to run). It parses with `sqlglot` (DuckDB dialect) and rejects:
- parse errors, empty input, and more than one statement;
- anything that isn't a read: the statement must be a `SELECT` (including `WITH ... SELECT` and set operations such as `UNION`), and no write, DDL, or command node may appear anywhere in the tree (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `COPY`, `ATTACH`, `PRAGMA`, `SET`, `INSTALL`/`LOAD`, ...);
- table functions and file reads (`read_csv('...')`, `'file.parquet'` used as a table, etc.);
- tables not in the schema (CTE names are allowed);
- columns that aren't in the referenced tables, aren't an alias defined in the query, and aren't a CTE's output column. A qualified column (`r.runner_horse`) must use a known table, alias or CTE as its qualifier.

Each problem is a short sentence naming the bad table or column, so the LLM can fix it on retry. DuckDB still reports anything subtler (wrong types, ambiguous columns) at run time.

### 3. Agent (`app/llm/ask_data.py`)

`ask(client, conn, question) -> AskResult`. One `complete()` call with a system prompt that lists the `runners` columns with their types and a one-line meaning, the categorical values (classes, goings, surfaces, distance categories, regions) and conventions (`winner = 1` for the winner, `race_class = '0'` means unclassed, one row per runner, `race_key` identifies a race, win rate = wins / runs). The LLM answers with JSON, either `{"sql": "..."}` or `{"refuse": "reason"}`, and is told to refuse write requests and questions the table can't answer.

- The SQL is checked; if it passes, it runs.
- On a malformed reply, a failed check or a DuckDB error, the problem is sent back for **one retry**. If the retry also fails, the result is a refusal (`reason="invalid"`).
- `AskResult { status: "answered" | "refused", sql, columns, rows, truncated, refusal, reason: None | "model" | "invalid", attempts: [Attempt{sql, check_errors, run_error, malformed}], tokens, latency_s }`.

### 4. CLI (`scripts/ask_data.py`)

`python -m scripts.ask_data "which trainers win most in Class 1 turf sprints?"` prints the SQL and the rows (or the refusal), using Ollama.

### 5. Eval (`scripts/eval_text_to_sql.py`, `scripts/text_to_sql_questions.json`)

38 questions: `{id, question, kind: "answerable" | "refuse", sql}` (reference SQL for the 30). `run` writes one JSONL line per question and run (resumable, like the other evals); `report` prints:

- **Execution accuracy** (answerable questions): the result matches the reference result. Rows are compared as multisets: integers exactly, other numbers within 0.005 or 0.1% (whichever is larger), a rate may be given as a percentage, text ignoring case; extra columns in the generated result are allowed (each reference column must match a generated column row for row), and row order is ignored (a top-N reference has a `LIMIT`, so the same N rows must come back). Questions with two fair readings (per race vs per runner, `race_key` vs `race_race_id`) list an accepted alternative query. Reported for the first attempt and after the retry.
- **Invalid SQL caught:** (a) planted set: hand-written bad queries (invented column, invented table, writes, multiple statements, file reads, `ATTACH`, `COPY`, `PRAGMA`), which must all be caught; (b) live: of the generated queries that were invalid (failed the check or failed in DuckDB), the share the check caught before anything ran.
- **Refusal rate:** correct refusals on the 8, false refusals on the 30, split by reason (model refused / gave up after retry).
- Retry success rate, mean latency and tokens.

The reference SQL is itself run in a test, so every reference query is valid and passes the check.

## Testing

- `tests/test_sql_check.py`: valid queries pass (aggregates, CTEs, joins of a CTE, `UNION`, `ORDER BY` an alias, window functions); every planted bad query is caught with a message naming the problem.
- `tests/test_sql_db.py`: the table loads; file reads fail even when run directly; the timeout and row cap work.
- `tests/test_ask_data.py` with `FakeLLMClient`: answered; model refusal; invented column → retry → answered; two bad replies → refused (`invalid`); malformed JSON → retry; DuckDB error → retry; a write is never executed.
- `tests/test_eval_text_to_sql.py`: result matching (order, extra columns, rounding, top-N), every reference query runs and passes the check, summary maths.

## Out of scope

An app endpoint or UI, other tables (horse profiles, models), charts, conversation follow-ups, hosted models.

## Done when

The eval metrics are in `TAKEAWAYS.md`, all tests run in CI, and the Render deploy is unchanged.
