import json
import random

import pytest

from app.llm.agent import Pick, RacePreview, Reason, run_agent
from app.llm.validate import build_facts, validate_preview
from app.llm.client import CircuitOpenError, ToolCall, TransientLLMError
from app.llm.tools import TOOL_SPECS, execute
from app.ml import registry
from tests.fakes import FakeLLMClient


def ctx():
    options = registry.get_race_context_options()
    course = options["courses"][0]
    return {
        "course": course,
        "going": options["goings"][0],
        "race_class": options["classes"][0],
        "region": options["courseRegions"][course],
        "surface": options["surfaces"][0],
        "distance_category": options["distanceCategories"][0],
    }


def ids(n=5, offset=0):
    return [h["profileId"] for h in registry.search_horses(limit=n + offset)][offset:]


def ranking_for(context, profile_ids):
    return execute("predict_field", {"context": context, "profile_ids": profile_ids})["ranking"]


def predict_call(call_id="c0", context=None, profile_ids=None, **context_changes):
    context = dict(context or ctx(), **context_changes)
    return ToolCall(call_id, "predict_field", {"context": context, "profile_ids": profile_ids or ids()})


def preview_dict(ranking, n=3):
    return {
        "picks": [
            {
                "horse": r["horse"],
                "model_rank": r["model_rank"],
                "reasons": [
                    {"claim": "Elo rating before the race.", "field": "horse_elo_before", "value": r["horse_elo_before"]}
                ],
            }
            for r in ranking[:n]
        ],
        "summary": "The model favors the top-rated horse.",
    }


def preview_json(ranking, n=3):
    return json.dumps(preview_dict(ranking, n))


def answer_from_last_tool_result(messages):
    """Fake LLM turn that builds a valid preview from the real predict_field output."""
    for message in reversed(messages):
        if message["role"] == "tool" and message["name"] == "predict_field":
            return preview_json(json.loads(message["content"])["ranking"])
    raise AssertionError("no predict_field result in the conversation")


def run(script, **kwargs):
    fake = FakeLLMClient(script)
    kwargs.setdefault("context", ctx())
    kwargs.setdefault("profile_ids", ids())
    return run_agent(fake, **kwargs), fake


# --- the roadmap's five cases ---------------------------------------------------


def test_correct_tool_sequence_returns_a_valid_preview():
    result, fake = run([predict_call(), answer_from_last_tool_result])
    assert result.status == "verified" and result.fallback_reason is None
    assert [p.model_rank for p in result.preview.picks] == [1, 2, 3]
    assert result.steps == 2 and result.repaired is False
    assert [(c["name"], c["ok"]) for c in result.tool_calls] == [("predict_field", True)]
    assert result.model_ranking == ranking_for(ctx(), ids())

    system, first_messages, offered = fake.chat_calls[0]
    assert offered == TOOL_SPECS
    prompt = first_messages[0]["content"]
    for horse in registry.search_horses(limit=5):
        assert str(horse["profileId"]) in prompt and horse["horse"] in prompt
    assert "predict_field" in system


def test_bad_tool_argument_is_sent_back_and_a_fixed_retry_succeeds():
    result, fake = run([predict_call(course="Nowhere Park"), predict_call("c1"), answer_from_last_tool_result])
    assert result.status == "verified"
    assert [c["ok"] for c in result.tool_calls] == [False, True]
    assert "course" in result.tool_calls[0]["error"]
    error_message = fake.chat_calls[1][1][-1]
    assert error_message["role"] == "tool" and "error" in json.loads(error_message["content"])


def test_a_tool_that_fails_twice_is_disabled_and_the_run_can_still_finish():
    executed = []

    def spy(name, arguments):
        executed.append(name)
        return execute(name, arguments)

    bad = ToolCall("h", "horse_profile", {"name": "zzqqxx no such horse"})
    result, fake = run([predict_call(), bad, bad, bad, answer_from_last_tool_result], execute_tool=spy)
    assert result.status == "verified"
    assert executed == ["predict_field", "horse_profile", "horse_profile"]  # third call never ran
    third = json.loads(fake.chat_calls[4][1][-1]["content"])
    assert "disabled" in third["error"]


def test_predict_field_failing_twice_falls_back_to_the_model_ranking():
    result, fake = run([predict_call(course="Nowhere Park"), predict_call(course="Nowhere Park")])
    assert result.status == "fallback" and result.preview is None
    assert "predict_field" in result.fallback_reason
    assert result.model_ranking == ranking_for(ctx(), ids())
    assert len(fake.chat_calls) == 2


def test_hitting_the_step_limit_falls_back():
    lookup = ToolCall("h", "horse_profile", {"name": registry.search_horses(limit=1)[0]["horse"]})
    result, _ = run([lookup, lookup, lookup], max_steps=3)
    assert result.status == "fallback" and "step limit" in result.fallback_reason
    assert result.steps == 3
    assert result.model_ranking == ranking_for(ctx(), ids())


def test_malformed_final_json_gets_one_repair():
    result, fake = run([predict_call(), "Sure! Here is my analysis.", answer_from_last_tool_result])
    assert result.status == "verified" and result.repaired is True
    repair = fake.chat_calls[2][1][-1]
    assert repair["role"] == "user" and "rejected" in repair["content"]


def test_malformed_final_json_twice_falls_back():
    result, _ = run([predict_call(), "no json here", '{"picks": [}'])
    assert result.status == "fallback" and "invalid final answer" in result.fallback_reason
    assert result.model_ranking == ranking_for(ctx(), ids())


# --- final-answer checks ---------------------------------------------------------


def test_answering_before_predict_field_is_repaired():
    ranking = ranking_for(ctx(), ids())
    result, fake = run([preview_json(ranking), predict_call(), answer_from_last_tool_result])
    assert result.status == "verified" and result.repaired is True
    assert "predict_field" in fake.chat_calls[1][1][-1]["content"]


def test_predict_field_on_a_different_field_does_not_count():
    other = ids(4, offset=10)
    script = [
        predict_call(profile_ids=other),
        answer_from_last_tool_result,
        predict_call("c1"),
        answer_from_last_tool_result,
    ]
    result, fake = run(script)
    assert result.status == "verified" and result.repaired is True
    assert "this race's field" in fake.chat_calls[2][1][-1]["content"]


def test_llm_errors_fall_back_to_the_model_ranking():
    for error in (TransientLLMError("timeout"), CircuitOpenError("open")):
        result, _ = run([predict_call(), error])
        assert result.status == "fallback" and "LLM" in result.fallback_reason
        assert result.model_ranking == ranking_for(ctx(), ids())


def test_an_invalid_request_raises_before_calling_the_llm():
    fake = FakeLLMClient([])
    with pytest.raises(ValueError, match="profile_ids"):
        run_agent(fake, ctx(), ids(2))
    assert fake.chat_calls == []


def check_preview(preview_obj, ranking):
    """Phase 2's structural checks now live in the validator."""
    fixed, report = validate_preview(preview_obj, build_facts(ctx(), ranking))
    return fixed, report.errors


def preview(*picks):
    return RacePreview(picks=list(picks), summary="s")


def pick(horse, rank, field="model_rank", value="rank"):
    value = rank if value == "rank" else value
    return Pick(horse=horse, model_rank=rank, reasons=[Reason(claim="c", field=field, value=value)])


def test_check_preview_reports_each_kind_of_error():
    ranking = ranking_for(ctx(), ids())
    top, second = ranking[0]["horse"], ranking[1]["horse"]
    cases = [
        (preview(pick(top, 2)), "model_rank 1"),
        (preview(pick("Invented Horse", 1)), "not in this field"),
        (preview(pick(top, 1), pick(top, 1)), "twice"),
        (preview(pick(top, 1, field="runner_rpr")), "post-race"),
        (preview(pick(top, 1, field="gut_feeling")), "not a citable field"),
    ]
    for bad, message in cases:
        _, errors = check_preview(bad, ranking)
        assert any(message in e for e in errors), (message, errors)
    _, errors = check_preview(preview(pick(top, 1), pick(second, 2)), ranking)
    assert errors == []


def test_check_preview_accepts_a_name_without_its_country_suffix():
    ranking = [
        {"horse": "Alpha (IRE)", "model_rank": 1},
        {"horse": "Beta (GB)", "model_rank": 2},
        {"horse": "Gamma", "model_rank": 3},
    ]
    fixed, errors = check_preview(preview(pick("Alpha", 1), pick("Gamma", 3)), ranking)
    assert errors == []
    assert [p.horse for p in fixed.picks] == ["Alpha (IRE)", "Gamma"]


def test_preview_schema_limits_picks_and_needs_reasons():
    with pytest.raises(ValueError):
        RacePreview(picks=[], summary="s")
    with pytest.raises(ValueError):
        RacePreview(picks=[pick("a", 1)] * 4, summary="s")
    with pytest.raises(ValueError):
        Pick(horse="a", model_rank=1, reasons=[])


# --- done-when: any field the custom race builder can create -----------------------


def random_fields(count, seed=7):
    rng = random.Random(seed)
    options = registry.get_race_context_options()
    pool = [h["profileId"] for h in registry.search_horses(limit=100_000)]
    sizes = [3, 40] + [rng.randint(3, 40) for _ in range(count - 2)]
    fields = []
    for size in sizes:
        course = rng.choice(options["courses"])
        context = {
            "course": course,
            "going": rng.choice(options["goings"]),
            "race_class": rng.choice(options["classes"]),
            "region": options["courseRegions"][course],
            "surface": rng.choice(options["surfaces"]),
            "distance_category": rng.choice(options["distanceCategories"]),
        }
        fields.append((context, rng.sample(pool, size)))
    return fields


def test_agent_produces_a_valid_preview_for_any_builder_field():
    for context, profile_ids in random_fields(25):
        script = [predict_call(context=context, profile_ids=profile_ids), answer_from_last_tool_result]
        result, _ = run(script, context=context, profile_ids=profile_ids)
        assert result.status == "verified", (context, len(profile_ids), result.fallback_reason)
        assert len(result.preview.picks) == 3


# --- review fixes ----------------------------------------------------------------


def test_two_bad_calls_in_one_turn_do_not_disable_the_tool_before_the_llm_sees_the_error():
    bad = predict_call(course="Nowhere Park")
    result, _ = run([[bad, ToolCall("c1", "predict_field", bad.arguments)], predict_call("c2"), answer_from_last_tool_result])
    assert result.status == "verified"
    assert [c["ok"] for c in result.tool_calls] == [False, False, True]


def test_an_invalid_answer_on_the_last_step_is_not_counted_as_a_repair():
    result, _ = run([predict_call(), "not json"], max_steps=2)
    assert result.status == "fallback" and result.repaired is False
    assert "invalid final answer" in result.fallback_reason and "step limit" in result.fallback_reason


def test_permanent_llm_errors_are_not_labelled_unavailable():
    from app.llm.client import LLMError

    result, _ = run([LLMError("model does not support tools")])
    assert result.status == "fallback"
    assert result.fallback_reason.startswith("LLM error") and "unavailable" not in result.fallback_reason
    result, _ = run([TransientLLMError("timeout")])
    assert result.fallback_reason.startswith("LLM unavailable")


def test_a_reason_citing_the_going_from_predict_field_is_accepted():
    ranking = ranking_for(ctx(), ids())
    good = preview(pick(ranking[0]["horse"], 1, field="going", value=ctx()["going"]))
    _, errors = check_preview(good, ranking)
    assert errors == []


# --- Phase 3: validation in the loop ---------------------------------------------

from app.llm.agent import SYSTEM_PROMPT  # noqa: E402


def answer_with(change):
    """Fake LLM turn: a valid preview from the real predict_field output, then `change(preview_dict, ranking)`."""

    def turn(messages):
        for message in reversed(messages):
            if message["role"] == "tool" and message["name"] == "predict_field":
                ranking = json.loads(message["content"])["ranking"]
                data = preview_dict(ranking)
                change(data, ranking)
                return json.dumps(data)
        raise AssertionError("no predict_field result")

    return turn


def wrong_elo(data, ranking):
    data["picks"][1]["reasons"].append(
        {"claim": "Elo rating.", "field": "horse_elo_before", "value": (ranking[1]["horse_elo_before"] or 0) + 250}
    )


def all_wrong(data, ranking):
    for pick_data in data["picks"]:
        for reason_data in pick_data["reasons"]:
            reason_data["value"] = 99999


def test_a_verified_first_answer_has_matching_before_and_after_reports():
    result, _ = run([predict_call(), answer_from_last_tool_result])
    assert result.status == "verified"
    assert result.first_report.ok and result.final_report.ok
    assert result.first_report.total_claims == 3


def test_failed_claims_are_sent_back_and_a_fixed_answer_is_verified():
    result, fake = run([predict_call(), answer_with(wrong_elo), answer_from_last_tool_result])
    assert result.status == "verified" and result.repaired is True
    assert not result.first_report.ok and result.first_report.unsupported_claims == 1
    assert result.final_report.ok
    retry = fake.chat_calls[2][1][-1]["content"]
    assert "rejected" in retry and "horse_elo_before" in retry


def test_claims_failing_twice_are_dropped_and_the_preview_is_partial():
    result, _ = run([predict_call(), answer_with(wrong_elo), answer_with(wrong_elo)])
    assert result.status == "partial" and result.fallback_reason is None
    assert [len(p.reasons) for p in result.preview.picks] == [1, 1, 1]
    assert result.preview.summary.startswith("The model ranks ")
    assert result.final_report.ok and result.final_report.total_claims == 3
    assert result.first_report.unsupported_claims == 1


def test_nothing_verified_falls_back_to_the_ranking():
    result, _ = run([predict_call(), answer_with(all_wrong), answer_with(all_wrong)])
    assert result.status == "fallback" and result.fallback_reason == "no verified claims"
    assert result.preview is None and result.model_ranking == ranking_for(ctx(), ids())


def test_a_failing_answer_on_the_last_step_is_pruned_without_a_retry():
    result, fake = run([predict_call(), answer_with(wrong_elo)], max_steps=2)
    assert result.status == "partial" and result.repaired is False
    assert len(fake.chat_calls) == 2


def test_a_true_declared_comparison_is_verified():
    def declare_highest_probability(data, ranking):
        data["picks"][0]["reasons"] = [
            {
                "claim": "Highest win probability in the field.",
                "field": "win_probability",
                "value": ranking[0]["win_probability"],
                "comparison": {"kind": "highest", "scope": "field"},
            }
        ]

    result, _ = run([predict_call(), answer_with(declare_highest_probability)])
    assert result.status == "verified", result.first_report.errors


def test_the_system_prompt_documents_comparisons():
    assert '"comparison"' in SYSTEM_PROMPT and '"kind"' in SYSTEM_PROMPT and "removed" in SYSTEM_PROMPT


def test_pruning_repeats_until_the_returned_claims_all_verify():
    def picks_rank_claims(data, ranking):
        # Pick 1 has only a wrong value (dropped); pick 2 claims "2nd among the picks",
        # which stops being true once pick 1 is dropped.
        data["picks"][0]["reasons"] = [{"claim": "Elo.", "field": "horse_elo_before", "value": 99999}]
        data["picks"][1]["reasons"] = [
            {
                "claim": "Second in win probability among the picks.",
                "field": "win_probability",
                "value": ranking[1]["win_probability"],
                "comparison": {"kind": "rank", "scope": "picks", "rank": 2},
            },
            {"claim": "Its win probability.", "field": "win_probability", "value": ranking[1]["win_probability"]},
        ]
        data["picks"] = data["picks"][:2]

    result, _ = run([predict_call(), answer_with(picks_rank_claims), answer_with(picks_rank_claims)])
    assert result.status == "partial"
    assert result.final_report.ok and result.final_report.unsupported_claims == 0
    assert [r.claim for p in result.preview.picks for r in p.reasons] == ["Its win probability."]


def test_validation_retried_is_set_only_for_validation_failures():
    result, _ = run([predict_call(), "not json", answer_with(wrong_elo)])
    assert result.repaired is True and result.validation_retried is False and result.status == "partial"
    result, _ = run([predict_call(), answer_with(wrong_elo), answer_from_last_tool_result])
    assert result.validation_retried is True


def test_a_preview_stops_at_its_time_budget():
    ticks = iter(range(0, 1000, 100))  # every clock read advances 100 s
    lookup = ToolCall("h", "horse_profile", {"name": registry.search_horses(limit=1)[0]["horse"]})
    result, fake = run([lookup, lookup, lookup, lookup], time_budget_s=250, clock=lambda: next(ticks))
    assert result.status == "fallback" and "time limit" in result.fallback_reason
    assert len(fake.chat_calls) < 4
