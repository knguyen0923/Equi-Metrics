import json

from app.llm.client import ToolCall
from app.llm.tools import execute
from scripts.eval_previews import classify_error, question_for, run_all, summarize
from scripts.eval_race_agent import done_ids, sample_fields
from tests.fakes import FakeLLMClient

RANKING = [{"horse": "Alpha (GB)"}, {"horse": "Beta"}, {"horse": "Gamma"}]


def test_question_for_rotates_four_kinds_and_names_horses():
    kinds = [question_for(i, RANKING)[0] for i in range(5)]
    assert kinds == ["preview", "jockey_trainer", "profile", "why_above", "preview"]
    assert "Alpha (GB)" in question_for(2, RANKING)[1]
    why = question_for(3, RANKING)[1]
    assert "Alpha (GB)" in why and "Beta" in why
    assert question_for(1, RANKING) == question_for(1, RANKING)


def test_classify_error():
    assert classify_error("'X' is not in this field") == "invented_horse"
    assert classify_error("A has model_rank 1, not 2") == "wrong_rank"
    assert classify_error("field 'runner_rpr' is a post-race value and can't be cited") == "forbidden_field"
    assert classify_error("field 'speed' is not a citable field") == "unknown_field"
    assert classify_error("A: horse_elo_before is 1500.0 in the data, not 1600") == "wrong_value"
    assert classify_error("A is not the highest pedigree_score in the field (1 vs 2)") == "false_comparison"
    assert classify_error("A is rank 2 for x in the field, not 1") == "false_comparison"
    assert classify_error("A: claim 'Best' makes a comparison; declare it") == "undeclared_comparison"
    assert classify_error("A: claim 'has model_rank 1' makes a comparison; declare it") == "undeclared_comparison"
    assert classify_error("A is not the highest model_rank in the field (1 vs 3)") == "false_comparison"
    assert classify_error("something new") == "other"


def preview_turn(wrong_value=False):
    def turn(messages):
        ranking = next(json.loads(m["content"])["ranking"] for m in reversed(messages) if m["role"] == "tool")
        reasons = [{"claim": "Win chance.", "field": "win_probability", "value": ranking[0]["win_probability"]}]
        if wrong_value:
            reasons.append({"claim": "Elo.", "field": "horse_elo_before", "value": 99999})
        reasons.append(
            {
                "claim": "Highest win probability in the field.",
                "field": "win_probability",
                "value": ranking[0]["win_probability"],
                "comparison": {"kind": "highest"},
            }
        )
        return json.dumps({"picks": [{"horse": ranking[0]["horse"], "model_rank": 1, "reasons": reasons}], "summary": "s"})

    return turn


def test_run_all_records_before_and_after_and_resumes(tmp_path):
    out = tmp_path / "r.jsonl"
    fields = sample_fields(2, seed=3)
    (f0, c0, ids0), (f1, c1, ids1) = fields
    script = [
        ToolCall("a", "predict_field", {"context": c0, "profile_ids": ids0}),
        preview_turn(),
        ToolCall("b", "predict_field", {"context": c1, "profile_ids": ids1}),
        preview_turn(wrong_value=True),
        preview_turn(),
    ]
    run_all(FakeLLMClient(script), fields, out, log=lambda m: None)
    first, second = [json.loads(line) for line in out.read_text().splitlines()]

    assert first["question_kind"] == "preview" and second["question_kind"] == "jockey_trainer"
    assert first["status"] == "verified" and first["first_ok"] is True
    assert (first["before_claims"], first["before_unsupported"], first["after_claims"]) == (2, 0, 2)
    assert first["comparisons_declared"] == 1
    assert second["status"] == "verified" and second["repaired"] is True and second["first_ok"] is False
    assert (second["before_claims"], second["before_unsupported"]) == (3, 1)
    assert second["rejections"] == {"wrong_value": 1}
    assert second["first_preview"] and second["preview"]
    ranking = execute("predict_field", {"context": c1, "profile_ids": ids1})["ranking"]
    assert second["question"] == question_for(1, ranking)[1]

    again = FakeLLMClient([])
    run_all(again, fields, out, log=lambda m: None)
    assert again.chat_calls == [] and done_ids(out) == {f0, f1}


def row(status="verified", first_ok=True, repaired=False, retried=None, before=(3, 0), after=(3, 0), rejections=None, kind="preview",
        comparisons=1, tools=("predict_field",), latency=10.0, steps=2):
    return {
        "status": status,
        "first_ok": first_ok,
        "repaired": repaired,
        "validation_retried": repaired if retried is None else retried,
        "before_claims": before[0],
        "before_unsupported": before[1],
        "after_claims": after[0],
        "after_unsupported": after[1],
        "rejections": rejections or {},
        "question_kind": kind,
        "comparisons_declared": comparisons,
        "tools_used": list(tools),
        "latency_s": latency,
        "steps": steps,
        "fallback_reason": None if status != "fallback" else "no verified claims",
    }


def test_summarize():
    rows = [
        row(latency=10),
        row(first_ok=False, repaired=True, before=(4, 2), after=(4, 0), rejections={"wrong_value": 2}, kind="profile",
            tools=("predict_field", "horse_profile"), latency=20, steps=4),
        row(status="partial", first_ok=False, repaired=True, before=(3, 1), after=(2, 0),
            rejections={"false_comparison": 1}, latency=30, steps=3),
        row(status="fallback", first_ok=None, before=(0, 0), after=(0, 0), comparisons=0, latency=40, steps=8),
        row(status="partial", first_ok=False, repaired=True, retried=False, before=(2, 1), after=(1, 0), latency=50),
    ]
    s = summarize(rows)
    assert s["fields"] == 5
    assert (s["claims_generated"], s["claims_rejected"], s["claims_shown"]) == (12, 4, 10)
    assert s["unsupported_before"] == 4 / 12 and s["unsupported_after"] == 0.0
    assert s["status_rates"] == {"verified": 0.4, "partial": 0.4, "fallback": 0.2}
    assert s["retry_success_rate"] == 0.5  # the parse-repair-only row is not a validation retry
    assert s["rejections"] == {"wrong_value": 2, "false_comparison": 1}
    assert s["comparisons_declared"] == 4
    assert s["tool_counts"] == {"predict_field": 5, "horse_profile": 1}
    assert s["by_question"]["profile"] == {"fields": 1, "verified_rate": 1.0, "unsupported_before": 0.5}
    assert (s["latency_p50"], s["latency_p95"], s["mean_steps"]) == (30, 50, 3.8)
