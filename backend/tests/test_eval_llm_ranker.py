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
