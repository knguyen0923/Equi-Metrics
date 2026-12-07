"""The in-memory DuckDB of held-out races: loads the runners table, refuses
file and network access even for unchecked SQL, and caps time and rows."""

import duckdb
import pytest

from app.llm.sql_db import QueryTimeout, open_database, run_query, schema


@pytest.fixture(scope="module")
def conn():
    return open_database()


def test_runners_table_loads(conn):
    assert conn.execute("SELECT COUNT(*), COUNT(DISTINCT race_key) FROM runners").fetchone() == (16016, 1770)


def test_schema_lists_columns_with_types(conn):
    tables = schema(conn)
    assert list(tables) == ["runners"]
    assert tables["runners"]["runner_horse"] == "VARCHAR"
    assert tables["runners"]["race_date"] == "DATE"
    assert len(tables["runners"]) == 50


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('app/ml/data/test_races.csv')",
        "SELECT * FROM 'app/ml/data/test_races.csv'",
        "COPY runners TO 'leak.csv'",
        "ATTACH 'other.db'",
        "SET enable_external_access = true",
    ],
)
def test_external_access_is_blocked_at_the_database_level(conn, sql):
    with pytest.raises(duckdb.Error):
        conn.execute(sql)


def test_run_query_refuses_stacked_statements(conn):
    with pytest.raises(duckdb.Error):
        run_query(conn, "SELECT 1; CREATE TABLE pwn AS SELECT 1")
    assert "pwn" not in {t for (t,) in conn.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_memory_limit_is_set_and_locked(conn):
    assert conn.execute("SELECT current_setting('memory_limit')").fetchone()[0] == "953.6 MiB"
    with pytest.raises(duckdb.Error):
        conn.execute("SET memory_limit = '100GB'")


def test_rows_are_capped(conn):
    result = run_query(conn, "SELECT runner_horse FROM runners", max_rows=10)
    assert result.columns == ["runner_horse"] and len(result.rows) == 10 and result.truncated


def test_small_results_are_not_truncated(conn):
    result = run_query(conn, "SELECT COUNT(*) AS n FROM runners")
    assert result.rows == [(16016,)] and not result.truncated


def test_slow_queries_are_interrupted(conn):
    slow = "SELECT COUNT(*) FROM runners a, runners b, runners c"
    with pytest.raises(QueryTimeout):
        run_query(conn, slow, timeout_s=0.2)
    assert run_query(conn, "SELECT 1").rows == [(1,)]  # connection still usable
