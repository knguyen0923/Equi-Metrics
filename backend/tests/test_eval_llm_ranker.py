import json

import pandas as pd
import pytest

from scripts.eval_llm_ranker import (
    aggregate,
    done_keys,
    pick_example_races,
    sample_races,
    true_order,
)


def frame(key, n, winners=1):
    return pd.DataFrame(
        {
            "race_key": [key] * n,
            "runner_horse": [f"{key}-h{i}" for i in range(n)],
            "winner": [1 if i < winners else 0 for i in range(n)],
            "runner_position": list(range(1, n + 1)),
        }
    )


def races(n_races=20, runners=6):
    return [(f"r{i:02d}", frame(f"r{i:02d}", runners)) for i in range(n_races)]


def test_pick_example_races_needs_enough_runners():
    pool = [("a", frame("a", 3)), ("b", frame("b", 6)), ("c", frame("c", 7)), ("d", frame("d", 8)), ("e", frame("e", 9))]
    assert [k for k, _ in pick_example_races(pool, n=3)] == ["b", "c", "d"]


def test_sample_is_deterministic_and_seeded():
    pool = races()
    a = [k for k, _ in sample_races(pool, set(), 5, seed=1)]
    assert a == [k for k, _ in sample_races(pool, set(), 5, seed=1)]
    assert a != [k for k, _ in sample_races(pool, set(), 5, seed=2)]
    assert len(a) == 5


def test_sample_excludes_example_races_and_caps_at_pool_size():
    pool = races(6)
    keys = [k for k, _ in sample_races(pool, {"r00", "r01"}, 100, seed=1)]
    assert sorted(keys) == ["r02", "r03", "r04", "r05"]


def test_true_order_uses_position_with_nan_last_and_stable_ties():
    df = pd.DataFrame(
        {
            "runner_horse": ["A", "B", "C", "D"],
            "runner_position": [2, None, 1, 2],
        }
    )
    assert true_order(df) == ["C", "A", "D", "B"]


def test_done_keys(tmp_path):
    path = tmp_path / "r.jsonl"
    assert done_keys(path) == set()
    path.write_text(
        json.dumps({"config": "zero_shot", "run": 0, "race_key": "r1"})
        + "\n"
        + json.dumps({"config": "few_shot", "run": 1, "race_key": "r2"})
        + "\n"
    )
    assert done_keys(path) == {("zero_shot", 0, "r1"), ("few_shot", 1, "r2")}


def row(config, run, key, top1, valid=True, retried=False):
    return {
        "config": config,
        "run": run,
        "race_key": key,
        "valid": valid,
        "retried": retried,
        "top1": top1,
        "ndcg3": top1 * 0.5,
        "input_tokens": 100,
        "output_tokens": 10,
        "latency_s": 2.0,
    }


def test_aggregate_means_std_invalid_and_retry_rates():
    rows = [
        row("c", 0, "r1", 1),
        row("c", 0, "r2", 0, valid=False, retried=True),
        row("c", 1, "r1", 1, retried=True),
        row("c", 1, "r2", 1),
    ]
    out = aggregate(rows, ["c"])["c"]
    assert out["runs"] == [{"top1": 0.5, "ndcg3": 0.25}, {"top1": 1.0, "ndcg3": 0.5}]
    assert out["top1_mean"] == pytest.approx(0.75)
    assert out["top1_std"] == pytest.approx(0.25)
    assert out["invalid_rate"] == pytest.approx(0.25)
    assert out["retry_rate"] == pytest.approx(0.5)
    assert out["latency_mean"] == pytest.approx(2.0)
    assert (out["tokens_in"], out["tokens_out"]) == (400, 40)


def test_aggregate_single_run_has_zero_std_and_missing_config_is_skipped():
    out = aggregate([row("c", 0, "r1", 1)], ["c", "other"])
    assert out["c"]["top1_std"] == 0.0
    assert "other" not in out


# ---- runner -------------------------------------------------------------

from app.llm.client import CircuitOpenError, LLMResponse, TransientLLMError  # noqa: E402
from scripts.eval_llm_ranker import format_report, run_all, run_config_race  # noqa: E402
from tests.fakes import FakeLLMClient  # noqa: E402


def ok(*names):
    return LLMResponse(text=json.dumps({"order": list(names)}), input_tokens=100, output_tokens=10, latency_s=1.5)


def three(key="r1"):
    return frame(key, 3)  # winner is r1-h0


def test_run_config_race_scores_real_names():
    fake = FakeLLMClient([ok("r1-h0", "r1-h1", "r1-h2")])
    row = run_config_race(fake, "zero_shot", 0, "r1", three(), [])
    assert row["top1"] == 1.0 and row["ndcg3"] == 1.0 and row["valid"] is True
    assert row["config"] == "zero_shot" and row["race_key"] == "r1" and row["run"] == 0
    assert row["input_tokens"] == 100 and row["latency_s"] == 1.5


def test_run_config_race_anonymized_maps_labels_back():
    # Sorted by name, Horse A is r1-h0 (the winner), Horse B is r1-h1.
    hit = run_config_race(FakeLLMClient([ok("Horse A", "Horse B", "Horse C")]), "anonymized", 0, "r1", three(), [])
    miss = run_config_race(FakeLLMClient([ok("Horse B", "Horse A", "Horse C")]), "anonymized", 0, "r1", three(), [])
    assert hit["top1"] == 1.0 and miss["top1"] == 0.0
    fake = FakeLLMClient([ok("Horse A", "Horse B", "Horse C")])
    run_config_race(fake, "anonymized", 0, "r1", three(), [])
    assert "r1-h0" not in fake.calls[0][1]


def test_run_config_race_few_shot_includes_examples_and_invalid_scores_zero():
    fake = FakeLLMClient([ok("x"), ok("y")])
    row = run_config_race(fake, "few_shot", 0, "r1", three(), [("EXAMPLE_CARD", ["a", "b"])])
    assert "EXAMPLE_CARD" in fake.calls[0][1]
    assert row["valid"] is False and row["top1"] == 0.0 and row["ndcg3"] == 0.0 and row["retried"] is True


def test_run_config_race_transient_error_becomes_invalid_row():
    row = run_config_race(FakeLLMClient([TransientLLMError("down")]), "zero_shot", 0, "r1", three(), [])
    assert row["valid"] is False and row["top1"] == 0.0 and "down" in row["error"]


def test_run_all_writes_rows_and_resumes(tmp_path):
    out = tmp_path / "r.jsonl"
    pool = [("r1", three("r1")), ("r2", three("r2"))]
    script = [ok(f"{k}-h0", f"{k}-h1", f"{k}-h2") for k in ("r1", "r2")] * 2
    fake = FakeLLMClient(script)
    run_all(lambda run: fake, ["zero_shot", "anonymized"][:1], 2, pool, [], out, log=lambda m: None)
    lines = out.read_text().splitlines()
    assert len(lines) == 4 and len(fake.calls) == 4  # 1 config x 2 runs x 2 races
    again = FakeLLMClient([])
    run_all(lambda run: again, ["zero_shot"], 2, pool, [], out, log=lambda m: None)
    assert again.calls == [] and len(out.read_text().splitlines()) == 4


def test_run_all_stops_on_open_circuit_and_keeps_rows(tmp_path):
    out = tmp_path / "r.jsonl"
    pool = [("r1", three("r1")), ("r2", three("r2"))]
    fake = FakeLLMClient([ok("r1-h0", "r1-h1", "r1-h2"), CircuitOpenError("open")])
    with pytest.raises(CircuitOpenError):
        run_all(lambda run: fake, ["zero_shot"], 1, pool, [], out, log=lambda m: None)
    assert len(out.read_text().splitlines()) == 1


def test_format_report_labels_unfair_and_approximate_rows():
    agg = aggregate([row("zero_shot", 0, "r1", 1)], ["zero_shot"])
    baselines = [
        ("Favorite (lowest runner_sp_dec)", {"races": 1, "excluded": 0, "top1": 0.4, "ndcg3": 0.6}),
        ("XGBRanker as-is", {"races": 1, "excluded": 0, "top1": 0.7, "ndcg3": 0.8}),
        ("XGBRanker, RPR/TSR masked", {"races": 1, "excluded": 0, "top1": 0.3, "ndcg3": 0.5}),
    ]
    text = format_report(agg, baselines, n_races=1)
    assert "zero_shot" in text and "Favorite" in text
    assert "not a fair opponent" in text and "approximate" in text


def test_done_keys_ignores_transient_failures_so_resume_retries_them(tmp_path):
    path = tmp_path / "r.jsonl"
    good = {"config": "zero_shot", "run": 0, "race_key": "r1", "error": None}
    down = {"config": "zero_shot", "run": 0, "race_key": "r2", "error": "transient: Ollama unreachable"}
    bad_output = {"config": "zero_shot", "run": 0, "race_key": "r3", "error": "missing runner: A"}
    path.write_text("\n".join(json.dumps(r) for r in (good, down, bad_output)) + "\n")
    assert done_keys(path) == {("zero_shot", 0, "r1"), ("zero_shot", 0, "r3")}


def test_run_all_retries_transient_rows_and_load_rows_keeps_the_latest(tmp_path):
    from scripts.eval_llm_ranker import _load_rows

    out = tmp_path / "r.jsonl"
    pool = [("r1", three("r1"))]
    run_all(lambda run: FakeLLMClient([TransientLLMError("down")]), ["zero_shot"], 1, pool, [], out, log=lambda m: None)
    fake = FakeLLMClient([ok("r1-h0", "r1-h1", "r1-h2")])
    run_all(lambda run: fake, ["zero_shot"], 1, pool, [], out, log=lambda m: None)
    assert len(fake.calls) == 1 and len(out.read_text().splitlines()) == 2
    rows = _load_rows(out)
    assert len(rows) == 1 and rows[0]["valid"] is True


def test_run_all_progress_counts_only_this_invocations_keys(tmp_path):
    out = tmp_path / "r.jsonl"
    other = {"config": "anonymized", "run": 0, "error": None}
    # 20 finished rows from another config, plus one finished row from this plan
    rows = [dict(other, race_key=f"x{i}") for i in range(20)]
    rows.append({"config": "zero_shot", "run": 0, "race_key": "r0", "error": None})
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    pool = [(f"r{i}", three(f"r{i}")) for i in range(11)]
    fake = FakeLLMClient([ok(f"r{i}-h0", f"r{i}-h1", f"r{i}-h2") for i in range(1, 11)])
    messages = []
    run_all(lambda run: fake, ["zero_shot"], 1, pool, [], out, log=messages.append)
    assert messages == ["11/11 rows, ~0.0 h left"]
