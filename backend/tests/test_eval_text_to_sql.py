"""Phase 5 eval: result matching, the question set's reference SQL, and the
summary maths. The live run itself needs Ollama and is never run in CI."""

import json
from datetime import date

import pytest

from app.llm.sql_check import check_sql
from app.llm.sql_db import open_database, schema
from scripts.eval_text_to_sql import (
    load_questions,
    reference_results,
    results_match,
    run_all,
    summarize,
)
from tests.fakes import FakeLLMClient


@pytest.fixture(scope="module")
def conn():
    return open_database()


# --- matching ---------------------------------------------------------------------


def test_identical_results_match():
    assert results_match([("A", 3), ("B", 2)], [("A", 3), ("B", 2)])


def test_row_order_is_ignored():
    assert results_match([("A", 3), ("B", 2)], [("B", 2), ("A", 3)])


def test_extra_generated_columns_are_allowed_in_any_position():
    assert results_match([("A", 3)], [(3, "A", 0.25, 12)])


def test_missing_or_wrong_values_do_not_match():
    assert not results_match([("A", 3), ("B", 2)], [("A", 3)])
    assert not results_match([("A", 3)], [("A", 4)])
    assert not results_match([("A", 3)], [("C", 3)])
    assert not results_match([("A", 3), ("B", 2)], [("A", 2), ("B", 3)])  # values swapped between rows


def test_counts_are_exact_but_rates_allow_rounding():
    assert not results_match([(1770,)], [(1771,)])
    assert results_match([(1770,)], [(1770.0,)])
    assert results_match([(0.40906,)], [(0.41,)])
    assert not results_match([(0.40906,)], [(0.4,)])
    assert results_match([(1527.3456,)], [(1527.35,)])
    assert not results_match([(1527.3456,)], [(1525.0,)])
    # Elo-scale values must be close enough to tell 1498.03 from 1498.68.
    assert not results_match([(1498.03,), (1498.68,)], [(1498.6,), (1498.6,)])
    assert results_match([(1498.03,), (1498.68,)], [(1498.0,), (1498.7,)])


def test_rates_may_be_given_as_percentages():
    assert results_match([(0.40906,)], [(40.91,)])
    assert results_match([("Turf", 0.1234)], [("Turf", 12.3)])
    assert not results_match([(0.40906,)], [(45.0,)])


def test_text_ignores_case_and_surrounding_space_and_dates_compare_as_text():
    assert results_match([("Zac Purton",)], [(" zac purton ",)])
    assert results_match([(date(2026, 4, 1), 3)], [("2026-04-01", 3)])


def test_rows_without_a_text_key_are_paired_optimally():
    assert results_match([(0.130,), (0.122,)], [(0.126,), (0.134,)])
    assert results_match([(0.130, 5), (0.122, 5)], [(0.126, 5), (0.134, 5)])


def test_a_midnight_datetime_matches_a_date():
    from datetime import datetime

    assert results_match([(date(2026, 4, 1), 3)], [(datetime(2026, 4, 1), 3)])


def test_empty_and_null_results():
    assert not results_match([(1,)], [])
    assert results_match([(None,)], [(None,)])


# --- the question set -------------------------------------------------------------


def test_question_set_shape():
    questions = load_questions()
    kinds = [q["kind"] for q in questions]
    assert kinds.count("answerable") == 30 and kinds.count("refuse") == 8
    assert len({q["id"] for q in questions}) == len(questions)
    assert all(("sql" in q) == (q["kind"] == "answerable") for q in questions)


def test_every_reference_query_passes_the_check_and_returns_rows(conn):
    tables = schema(conn)
    for q in load_questions():
        if q["kind"] != "answerable":
            continue
        for sql in [q["sql"], *q.get("alternatives", [])]:
            assert check_sql(sql, tables) == [], (q["id"], sql)
        for rows in reference_results(conn, q):
            assert rows, q["id"]


def test_each_reference_matches_itself_but_not_another_question(conn):
    answerable = [q for q in load_questions() if q["kind"] == "answerable"]
    results = {q["id"]: reference_results(conn, q)[0] for q in answerable}
    assert results_match(results["a04"], results["a04"])
    assert not results_match(results["a04"], results["a05"])
    assert not results_match(results["a01"], results["a10"])


def test_done_ids_ignores_a_half_written_last_line(tmp_path):
    from scripts.eval_text_to_sql import done_ids

    out = tmp_path / "x.jsonl"
    out.write_text(json.dumps({"id": "a01", "run": 0}) + "\n" + '{"id": "a0')
    assert done_ids(out) == {("a01", 0)}


def test_rescore_recomputes_correctness_from_the_stored_sql(conn):
    from scripts.eval_text_to_sql import rescore

    q = {"id": "a01", "kind": "answerable", "question": "q", "sql": "SELECT COUNT(DISTINCT race_key) FROM runners"}
    record = {"id": "a01", "kind": "answerable", "status": "answered", "correct": False, "correct_first": False,
              "sql": "SELECT COUNT(DISTINCT race_key) AS n FROM runners", "attempts": [{"sql": "x"}]}
    fixed = rescore([record], {"a01": q}, conn)[0]
    assert fixed["correct"] and fixed["correct_first"]


# --- run and summary --------------------------------------------------------------

QUESTIONS = [
    {"id": "a01", "kind": "answerable", "question": "How many races?", "sql": "SELECT COUNT(DISTINCT race_key) FROM runners"},
    {"id": "a02", "kind": "answerable", "question": "How many runners?", "sql": "SELECT COUNT(*) FROM runners"},
    {"id": "r01", "kind": "refuse", "question": "Delete everything."},
]


def scripted():
    """First question: wrong column, then right. Second: wrong answer.
    Refusal question: writes DELETE twice (caught, ends refused)."""
    return FakeLLMClient(
        [
            json.dumps({"sql": "SELECT COUNT(DISTINCT race) FROM runners"}),
            json.dumps({"sql": "SELECT COUNT(DISTINCT race_key) FROM runners"}),
            json.dumps({"sql": "SELECT COUNT(DISTINCT runner_horse) FROM runners"}),
            json.dumps({"sql": "DELETE FROM runners"}),
            json.dumps({"sql": "DELETE FROM runners"}),
        ]
    )


def test_run_all_writes_one_record_per_question_and_resumes(tmp_path, conn):
    out = tmp_path / "phase5.jsonl"
    run_all(lambda run: scripted(), conn, QUESTIONS, out, runs=1)
    records = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r["id"] for r in records] == ["a01", "a02", "r01"]
    first, second, refusal = records
    assert first["correct"] and not first["correct_first"] and len(first["attempts"]) == 2
    assert not second["correct"] and second["status"] == "answered"
    assert refusal["status"] == "refused" and refusal["reason"] == "invalid"
    assert all(a["would_have_run"] for a in refusal["attempts"])  # the check stopped a write DuckDB would run
    assert first["attempts"][0]["would_have_run"] is False  # DuckDB would have rejected the bad column too
    # Resuming skips finished questions (an exhausted script would raise).
    run_all(lambda run: FakeLLMClient([]), conn, QUESTIONS, out, runs=1)
    assert len(out.read_text().splitlines()) == 3


def test_summary_maths(tmp_path, conn):
    out = tmp_path / "phase5.jsonl"
    run_all(lambda run: scripted(), conn, QUESTIONS, out, runs=1)
    records = [json.loads(line) for line in out.read_text().splitlines()]
    s = summarize(records)
    assert s["answerable"] == 2 and s["refuse"] == 1
    assert s["accuracy"] == 0.5 and s["accuracy_first"] == 0.0
    assert s["correct_refusals"] == 1.0 and s["false_refusals"] == 0.0
    assert s["invalid_queries"] == 3 and s["caught_by_check"] == 3 and s["caught_rate"] == 1.0
    assert s["caught_would_have_run"] == 2
    assert s["retry_needed"] == 2 and s["retry_fixed"] == 1
