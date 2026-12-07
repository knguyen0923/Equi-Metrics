"""The schema check every generated query passes before it runs: read-only,
one statement, and only tables and columns that exist."""

import pytest

from app.llm.sql_check import PLANTED_INVALID, check_sql
from app.llm.sql_db import open_database, schema


@pytest.fixture(scope="module")
def tables():
    return schema(open_database())


VALID = [
    "SELECT runner_trainer, COUNT(*) AS runs FROM runners GROUP BY runner_trainer ORDER BY runs DESC LIMIT 5",
    "select count(*) from runners;",
    "WITH t AS (SELECT runner_trainer AS trainer, AVG(winner) AS win_rate FROM runners GROUP BY 1) "
    "SELECT trainer, win_rate FROM t WHERE win_rate > 0.2",
    "WITH t(trainer, wins) AS (SELECT runner_trainer, SUM(winner) FROM runners GROUP BY 1) SELECT trainer FROM t",
    "SELECT runner_horse FROM runners WHERE race_surface = 'Turf' UNION SELECT runner_horse FROM runners WHERE race_surface = 'AW'",
    "SELECT r.runner_horse, r.horse_elo_before FROM runners AS r WHERE r.winner = 1",
    "SELECT r.* FROM runners r LIMIT 3",
    "SELECT runner_horse, RANK() OVER (PARTITION BY race_key ORDER BY horse_elo_before DESC) AS rnk FROM runners",
    "SELECT x FROM (SELECT runner_age AS x FROM runners) AS s",
    "SELECT u.x FROM (SELECT runner_age FROM runners) AS u(x)",
    "SELECT RUNNER_HORSE FROM Runners WHERE race_key IN (SELECT race_key FROM runners WHERE race_class = 'Class 1')",
    "(SELECT 1)",
]


@pytest.mark.parametrize("sql", VALID)
def test_valid_read_queries_pass(sql, tables):
    assert check_sql(sql, tables) == []


@pytest.mark.parametrize("label,sql", PLANTED_INVALID)
def test_every_planted_invalid_query_is_caught(label, sql, tables):
    assert check_sql(sql, tables), label


def test_messages_name_the_problem(tables):
    assert any("prize_money" in p for p in check_sql("SELECT prize_money FROM runners", tables))
    assert any("races" in p for p in check_sql("SELECT * FROM races", tables))
    assert any("read" in p.lower() for p in check_sql("DELETE FROM runners", tables))
    assert any("one statement" in p for p in check_sql("SELECT 1; SELECT 2", tables))


def test_double_quoted_text_gets_a_hint(tables):
    problems = check_sql('SELECT COUNT(*) FROM runners WHERE race_class = "Class 1"', tables)
    assert problems and "single quotes" in problems[0]


def test_an_alias_cannot_vouch_for_its_own_column(tables):
    assert check_sql("SELECT prize_money AS prize_money FROM runners", tables)
    assert check_sql("SELECT SUM(prize_money) AS prize_money FROM runners", tables)
    assert check_sql("SELECT runner_age AS age FROM runners ORDER BY age", tables) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM runners, LATERAL read_csv('x')",
        "SELECT * FROM runners CROSS JOIN LATERAL read_text('/etc/passwd')",
        "SELECT * FROM (SELECT 1) t, LATERAL query('SELECT sql FROM sqlite_master') q",
        "SELECT * FROM runners, LATERAL duckdb_settings()",
        "SELECT runner_horse FROM runners WHERE runner_horse IN (SELECT * FROM query('SELECT 1'))",
        "SELECT current_setting('memory_limit')",
        "SELECT getenv('HOME')",
    ],
)
def test_lateral_and_system_functions_are_caught(sql, tables):
    assert check_sql(sql, tables)


def test_ordinary_functions_still_pass(tables):
    sql = "SELECT runner_trainer, ROUND(AVG(winner), 3), STRFTIME(race_date, '%Y-%m') FROM runners GROUP BY ALL"
    assert check_sql(sql, tables) == []
    assert check_sql("SELECT u.n FROM runners, UNNEST([1, 2]) AS u(n)", tables) == []


def test_unknown_qualifier_is_caught(tables):
    assert check_sql("SELECT x.runner_horse FROM runners r", tables)


def test_empty_and_unparseable_input(tables):
    assert check_sql("", tables)
    assert check_sql("   ;  ", tables)
    assert check_sql("SELEC runner_horse FRM runners", tables)
