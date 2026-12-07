"""The text-to-SQL agent with a scripted fake LLM: answer, refuse, one
checked retry, and writes never reaching the database."""

import json

import pytest

from app.llm.ask_data import SYSTEM_PROMPT, ask
from app.llm.client import TransientLLMError
from app.llm.sql_db import open_database
from tests.fakes import FakeLLMClient


@pytest.fixture
def conn():
    return open_database()


def sql(query):
    return json.dumps({"sql": query})


COUNT = "SELECT COUNT(*) AS runners FROM runners"


def test_answers_with_the_query_result(conn):
    fake = FakeLLMClient([sql(COUNT)])
    result = ask(fake, conn, "How many runners are there?")
    assert result.status == "answered" and result.reason is None
    assert result.sql == COUNT and result.columns == ["runners"] and result.rows == [(16016,)]
    assert len(result.attempts) == 1 and not result.attempts[0].check_errors
    system, user = fake.calls[0]
    assert system == SYSTEM_PROMPT and "How many runners are there?" in user


def test_prompt_describes_the_schema_and_values():
    for text in ["runners", "runner_trainer", "horse_elo_before", "VARCHAR", "Class 1", "Good To Firm", "Sprint", "winner"]:
        assert text in SYSTEM_PROMPT


def test_model_refusal(conn):
    fake = FakeLLMClient([json.dumps({"refuse": "The data has no prize money."})])
    result = ask(fake, conn, "Which horse won the most prize money?")
    assert result.status == "refused" and result.reason == "model"
    assert result.refusal == "The data has no prize money." and result.rows == []


def test_invented_column_is_sent_back_and_fixed(conn):
    fake = FakeLLMClient([sql("SELECT SUM(prize_money) FROM runners"), sql(COUNT)])
    result = ask(fake, conn, "q")
    assert result.status == "answered" and result.rows == [(16016,)]
    first, second = result.attempts
    assert any("prize_money" in e for e in first.check_errors) and not second.check_errors
    retry_prompt = fake.calls[1][1]
    assert "prize_money" in retry_prompt and "SELECT SUM(prize_money)" in retry_prompt


def test_two_bad_attempts_end_in_a_refusal(conn):
    fake = FakeLLMClient([sql("SELECT x FROM races"), sql("SELECT y FROM races")])
    result = ask(fake, conn, "q")
    assert result.status == "refused" and result.reason == "invalid"
    assert len(result.attempts) == 2 and result.rows == [] and result.refusal


def test_malformed_reply_gets_a_retry(conn):
    fake = FakeLLMClient(["Sure! The answer is 42.", sql(COUNT)])
    result = ask(fake, conn, "q")
    assert result.status == "answered" and result.attempts[0].malformed


def test_reply_with_both_or_neither_key_is_malformed(conn):
    fake = FakeLLMClient([json.dumps({"sql": COUNT, "refuse": "no"}), json.dumps({"query": COUNT})])
    result = ask(fake, conn, "q")
    assert result.status == "refused" and result.reason == "invalid"
    assert all(a.malformed for a in result.attempts)


def test_database_errors_get_a_retry(conn):
    bad_type = "SELECT runner_horse FROM runners WHERE race_date > 5 + 'x'"
    fake = FakeLLMClient([sql(bad_type), sql(COUNT)])
    result = ask(fake, conn, "q")
    assert result.status == "answered"
    assert result.attempts[0].run_error and not result.attempts[0].check_errors


def test_writes_never_reach_the_database(conn):
    fake = FakeLLMClient([sql("DELETE FROM runners"), sql("DROP TABLE runners")])
    result = ask(fake, conn, "Delete everything")
    assert result.status == "refused" and result.reason == "invalid"
    assert conn.execute("SELECT COUNT(*) FROM runners").fetchone() == (16016,)


def test_llm_errors_propagate(conn):
    with pytest.raises(TransientLLMError):
        ask(FakeLLMClient([TransientLLMError("down")]), conn, "q")


def test_code_fences_are_accepted(conn):
    fake = FakeLLMClient(["```json\n" + sql(COUNT) + "\n```"])
    assert ask(fake, conn, "q").status == "answered"


def test_cli_formats_answers_and_refusals(conn):
    from scripts.ask_data import format_result

    answered = ask(FakeLLMClient([sql("SELECT runner_horse, horse_elo_before FROM runners LIMIT 30")]), conn, "q")
    text = format_result(answered)
    assert text.startswith("SELECT runner_horse") and "runner_horse | horse_elo_before" in text
    assert "showing 20 rows" in text
    refused = ask(FakeLLMClient([json.dumps({"refuse": "No prize money in the data."})]), conn, "q")
    assert format_result(refused) == "Refused: No prize money in the data."


def test_unexpected_errors_while_fetching_count_as_run_errors(conn, monkeypatch):
    def boom(*args, **kwargs):
        raise OverflowError("interval out of range")

    monkeypatch.setattr("app.llm.ask_data.run_query", boom)
    result = ask(FakeLLMClient([sql(COUNT), sql(COUNT)]), conn, "q")
    assert result.status == "refused" and result.reason == "invalid"
    assert "interval out of range" in result.attempts[0].run_error
