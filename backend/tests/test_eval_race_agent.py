import json

from app.llm.client import TransientLLMError
from app.ml import registry
from scripts.eval_race_agent import done_ids, run_all, sample_fields, summarize, value_status
from tests.fakes import FakeLLMClient


def test_sample_fields_is_deterministic_and_realistic():
    fields = sample_fields(10, seed=42)
    assert fields == sample_fields(10, seed=42)
    assert fields != sample_fields(10, seed=43)
    regions = registry.get_race_context_options()["courseRegions"]
    for field_id, context, profile_ids in fields:
        assert field_id.startswith("f")
        assert 5 <= len(profile_ids) <= 12 and len(set(profile_ids)) == len(profile_ids)
        assert context["region"] == regions[context["course"]]
    assert len({f[0] for f in fields}) == 10


def tool_then_answer(context, profile_ids):
    from app.llm.client import ToolCall

    def answer(messages):
        ranking = json.loads(messages[-1]["content"])["ranking"]
        top = ranking[0]
        return json.dumps(
            {
                "picks": [
                    {
                        "horse": top["horse"],
                        "model_rank": 1,
                        "reasons": [
                            {"claim": "c", "field": "win_probability", "value": top["win_probability"]},
                            {"claim": "c", "field": "horse_elo_before", "value": -1},
                            {"claim": "c", "field": "jockey_win_rate", "value": 0.2},
                        ],
                    }
                ],
                "summary": "s",
            }
        )

    return [ToolCall("c0", "predict_field", {"context": context, "profile_ids": profile_ids}), answer]


def test_run_all_writes_one_row_per_field_and_resumes(tmp_path):
    out = tmp_path / "r.jsonl"
    fields = sample_fields(2, seed=1)
    script = [item for _, c, ids in fields for item in tool_then_answer(c, ids)]
    run_all(FakeLLMClient(script), fields, out, log=lambda m: None)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r["field_id"] for r in rows] == [f[0] for f in fields]
    row = rows[0]
    assert row["status"] == "ok" and row["steps"] == 2 and row["tool_errors"] == 0
    assert (row["values_checked"], row["values_matched"]) == (2, 1)  # jockey_win_rate is unchecked
    again = FakeLLMClient([])
    run_all(again, fields, out, log=lambda m: None)
    assert again.chat_calls == []


def test_llm_unavailable_rows_are_retried_on_resume(tmp_path):
    out = tmp_path / "r.jsonl"
    fields = sample_fields(1, seed=1)
    run_all(FakeLLMClient([TransientLLMError("down")]), fields, out, log=lambda m: None)
    assert done_ids(out) == set()
    _, context, ids = fields[0]
    run_all(FakeLLMClient(tool_then_answer(context, ids)), fields, out, log=lambda m: None)
    assert done_ids(out) == {fields[0][0]}


def test_value_status():
    row = {"win_probability": 51, "horse_elo_before": 1523.4, "runner_jockey": "A Jockey", "runner_or": None}
    assert value_status("win_probability", 51, row) is True
    assert value_status("horse_elo_before", 1523.0, row) is True  # within 1%
    assert value_status("horse_elo_before", 1400, row) is False
    assert value_status("runner_jockey", "a jockey ", row) is True
    assert value_status("runner_or", None, row) is True
    assert value_status("runner_or", 80, row) is False
    assert value_status("jockey_win_rate", 0.2, row) is None
    assert value_status("win_probability", "fifty", row) is False


def row(status="ok", reason=None, steps=2, latency=10.0, calls=1, errors=0, repaired=False, checked=2, matched=2, top3=True):
    return {
        "status": status,
        "fallback_reason": reason,
        "steps": steps,
        "latency_s": latency,
        "tool_calls": calls,
        "tool_errors": errors,
        "repaired": repaired,
        "values_checked": checked,
        "values_matched": matched,
        "picks_are_top": top3,
        "input_tokens": 100,
        "output_tokens": 10,
    }


def test_summarize():
    rows = [
        row(latency=10),
        row(latency=20, repaired=True, errors=1, calls=2, matched=1),
        row(status="fallback", reason="step limit (8) reached", steps=8, latency=30, checked=0, matched=0, top3=None),
        row(status="fallback", reason="invalid final answer after repair: x", latency=40, checked=0, matched=0, top3=None),
    ]
    s = summarize(rows)
    assert s["fields"] == 4 and s["valid_rate"] == 0.5 and s["repair_rate"] == 0.25
    assert s["fallback_reasons"] == {"step limit": 1, "invalid final answer after repair": 1}
    assert s["tool_error_rate"] == 1 / 5
    assert s["mean_steps"] == 3.5
    assert (s["latency_p50"], s["latency_p95"]) == (20, 40)
    assert s["value_match_rate"] == 3 / 4
    assert s["picks_are_top_rate"] == 1.0


def test_permanent_llm_errors_count_as_done(tmp_path):
    from app.llm.client import LLMError

    out = tmp_path / "r.jsonl"
    fields = sample_fields(1, seed=1)
    run_all(FakeLLMClient([LLMError("model does not support tools")]), fields, out, log=lambda m: None)
    assert done_ids(out) == {fields[0][0]}
