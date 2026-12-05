import pytest

from app.llm.client import CircuitOpenError, LLMResponse, TransientLLMError
from app.llm.ranking import (
    check_permutation,
    few_shot_prompt,
    parse_ranking,
    rank_race,
    zero_shot_prompt,
)
from tests.fakes import FakeLLMClient


def resp(text, tin=10, tout=5, lat=1.0):
    return LLMResponse(text=text, input_tokens=tin, output_tokens=tout, latency_s=lat)


def test_parse_clean_json():
    assert parse_ranking('{"order": ["A", "B"]}').order == ["A", "B"]


def test_parse_fenced_json():
    assert parse_ranking('```json\n{"order": ["A", "B"]}\n```').order == ["A", "B"]


def test_parse_json_with_prose_around_it():
    text = 'Sure! Here you go: {"order": ["A", "B"]} Hope that helps.'
    assert parse_ranking(text).order == ["A", "B"]


@pytest.mark.parametrize("text", ["not json", '{"order": "A"}', '{"rank": []}', "", '{"order": ["A",'])
def test_parse_rejects_bad_output(text):
    with pytest.raises(ValueError):
        parse_ranking(text)


def test_check_permutation_valid():
    assert check_permutation(["B", "A"], ["A", "B"]) == []


def test_check_permutation_reports_each_problem():
    errors = " | ".join(check_permutation(["A", "A", "Z"], ["A", "B", "C"]))
    assert "B" in errors and "C" in errors  # missing
    assert "Z" in errors  # invented
    assert "duplicate" in errors.lower() and "A" in errors


def test_check_permutation_is_exact_match():
    assert check_permutation(["a", "B"], ["A", "B"]) != []


RUNNERS = ["A", "B", "C"]


def test_rank_race_valid_first_try():
    fake = FakeLLMClient([resp('{"order": ["C", "A", "B"]}')])
    out = rank_race(fake, "sys", "user", RUNNERS)
    assert out.valid and not out.retried and out.order == ["C", "A", "B"] and out.error is None
    assert len(fake.calls) == 1


def test_rank_race_retries_once_with_error_and_sums_usage():
    fake = FakeLLMClient([resp('{"order": ["A", "B"]}', 10, 5, 1.0), resp('{"order": ["B", "A", "C"]}', 20, 6, 2.0)])
    out = rank_race(fake, "sys", "ORIGINAL", RUNNERS)
    assert out.valid and out.retried and out.order == ["B", "A", "C"]
    assert (out.input_tokens, out.output_tokens, out.latency_s) == (30, 11, 3.0)
    retry_prompt = fake.calls[1][1]
    assert "ORIGINAL" in retry_prompt and "C" in retry_prompt and "invalid" in retry_prompt.lower()


def test_rank_race_invalid_twice_gives_up():
    fake = FakeLLMClient([resp("nope"), resp('{"order": ["A"]}')])
    out = rank_race(fake, "sys", "user", RUNNERS)
    assert not out.valid and out.order is None and out.retried and out.error
    assert len(fake.calls) == 2


def test_rank_race_propagates_client_errors():
    with pytest.raises(TransientLLMError):
        rank_race(FakeLLMClient([TransientLLMError("x")]), "s", "u", RUNNERS)
    with pytest.raises(CircuitOpenError):
        rank_race(FakeLLMClient([CircuitOpenError("x")]), "s", "u", RUNNERS)


def test_prompts():
    assert "CARD" in zero_shot_prompt("CARD")
    prompt = few_shot_prompt("TARGET", [("EX1", ["B", "A"]), ("EX2", ["C", "D"])])
    assert prompt.index("EX1") < prompt.index("EX2") < prompt.index("TARGET")
    assert '"order": ["B", "A"]' in prompt and '"order": ["C", "D"]' in prompt
