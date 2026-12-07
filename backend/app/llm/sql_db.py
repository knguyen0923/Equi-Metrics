"""Phase 5: an in-memory DuckDB of the held-out races for text-to-SQL.

One table, `runners`, loaded from app/ml/data/test_races.csv (one row per
runner). After loading, external access is switched off and the
configuration locked, so even SQL that got past app/llm/sql_check.py could
not read files, write files, attach databases or install extensions. Writes
would only touch this throwaway in-memory copy, and the check blocks them
anyway.

Offline only (scripts and evals): duckdb is a dev dependency, and nothing
the app imports at startup imports this module.
"""

import threading
from dataclasses import dataclass
from pathlib import Path

import duckdb

TEST_RACES_CSV = Path(__file__).resolve().parent.parent / "ml" / "data" / "test_races.csv"


class QueryTimeout(Exception):
    pass


@dataclass(frozen=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool


def open_database(csv_path: Path = TEST_RACES_CSV) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE runners AS SELECT * FROM read_csv_auto(?)", [str(csv_path)])
    # A memory cap for large joins and sorts. It does not cover everything:
    # range() lists, for one, are not counted, and conn.interrupt() can't stop
    # a long scalar function either, so sql_check.py denies those functions.
    conn.execute("SET memory_limit = '1GB'")
    conn.execute("SET enable_external_access = false")
    conn.execute("SET lock_configuration = true")
    return conn


def schema(conn: duckdb.DuckDBPyConnection) -> dict[str, dict[str, str]]:
    """{table: {column: type}} from information_schema, in column order."""
    tables: dict[str, dict[str, str]] = {}
    rows = conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
    ).fetchall()
    for table, column, dtype in rows:
        tables.setdefault(table, {})[column] = dtype
    return tables


def run_query(
    conn: duckdb.DuckDBPyConnection, sql: str, max_rows: int = 200, timeout_s: float = 10.0
) -> QueryResult:
    """Run one (already checked) query, interrupting it after timeout_s
    (best effort: a long-running scalar function ignores the interrupt) and returning at most max_rows
    rows."""
    # check_sql already allows one statement; this is a second guard, since
    # DuckDB's execute() would run every statement in the string.
    if len(conn.extract_statements(sql)) != 1:
        raise duckdb.InvalidInputException("Only one statement may be run at a time.")
    timer = threading.Timer(timeout_s, conn.interrupt)
    timer.start()
    try:
        cursor = conn.execute(sql)
        rows = cursor.fetchmany(max_rows + 1)
    except duckdb.InterruptException as exc:
        raise QueryTimeout(f"The query took longer than {timeout_s:g} s and was stopped.") from exc
    finally:
        timer.cancel()
    columns = [d[0] for d in cursor.description] if cursor.description else []
    return QueryResult(columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows)
