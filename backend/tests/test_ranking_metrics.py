import math

import pandas as pd
import pytest

from scripts.ranking_metrics import (
    evaluate,
    ndcg_at_k,
    rank_by_column,
    single_winner_races,
    top1,
)


def race(key, rows):
    """rows: list of (horse, sp, winner)."""
    return pd.DataFrame(
        [{"race_key": key, "runner_horse": h, "runner_sp_dec": sp, "winner": w} for h, sp, w in rows]
    )


def test_top1():
    assert top1(["A", "B"], "A") is True
    assert top1(["B", "A"], "A") is False
    assert top1([], "A") is False


def test_ndcg_at_k_positions():
    rel = {"W": 1.0}
    assert ndcg_at_k(["W", "x", "y"], rel) == pytest.approx(1.0)
    assert ndcg_at_k(["x", "W", "y"], rel) == pytest.approx(1 / math.log2(3))
    assert ndcg_at_k(["x", "y", "W"], rel) == pytest.approx(1 / math.log2(4))
    assert ndcg_at_k(["x", "y", "z", "W"], rel) == 0.0


def test_ndcg_empty_relevance_is_zero():
    assert ndcg_at_k(["a"], {}) == 0.0


def test_single_winner_races_drops_dead_heats_and_winnerless():
    df = pd.concat(
        [
            race("r1", [("A", 2.0, 1), ("B", 3.0, 0)]),
            race("r2", [("A", 2.0, 1), ("B", 3.0, 1)]),  # dead heat
            race("r3", [("A", 2.0, 0), ("B", 3.0, 0)]),  # no winner
        ]
    )
    keys = [k for k, _ in single_winner_races(df)]
    assert keys == ["r1"]


def test_rank_by_column_sentinel_last_and_ties_stable():
    g = race("r", [("A", 0.0, 0), ("B", 5.0, 0), ("C", 2.0, 0), ("D", 2.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=True) == ["C", "D", "B", "A"]


def test_rank_by_column_descending():
    g = race("r", [("A", 1.0, 0), ("B", 5.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=False) == ["B", "A"]


def test_rank_by_column_all_missing_is_none():
    g = race("r", [("A", 0.0, 0), ("B", -1.0, 0)])
    assert rank_by_column(g, "runner_sp_dec", ascending=True) is None


def test_evaluate_counts_and_means():
    df = pd.concat(
        [
            race("r1", [("A", 2.0, 1), ("B", 3.0, 0), ("C", 4.0, 0)]),  # fav wins
            race("r2", [("A", 2.0, 0), ("B", 3.0, 1), ("C", 4.0, 0)]),  # fav 2nd
            race("r3", [("A", 0.0, 1), ("B", 0.0, 0)]),  # unpriced -> excluded
        ]
    )
    out = evaluate(
        single_winner_races(df),
        lambda g: rank_by_column(g, "runner_sp_dec", ascending=True),
    )
    assert out["races"] == 2
    assert out["excluded"] == 1
    assert out["top1"] == pytest.approx(0.5)
    assert out["ndcg3"] == pytest.approx((1.0 + 1 / math.log2(3)) / 2)


def test_evaluate_with_no_races():
    out = evaluate([], lambda g: None)
    assert out == {"races": 0, "excluded": 0, "top1": 0.0, "ndcg3": 0.0}


def test_mask_ratings_neutralizes_rating_columns_without_mutating_input():
    from scripts.eval_ranker import mask_ratings

    g = pd.DataFrame(
        {
            "runner_horse": ["A", "B", "C"],
            "runner_rpr": [100.0, 90.0, -1.0],
            "runner_tsr": [80.0, 70.0, -1.0],
            "rpr_rank": [1.0, 2.0, 3.0],
            "tsr_rank": [1.0, 2.0, 3.0],
            "rpr_missing": [0, 0, 1],
            "tsr_missing": [0, 0, 1],
        }
    )
    masked = mask_ratings(g)
    assert (masked["runner_rpr"] == -1.0).all() and (masked["runner_tsr"] == -1.0).all()
    assert (masked["rpr_missing"] == 1).all() and (masked["tsr_missing"] == 1).all()
    assert (masked["rpr_rank"] == 2.0).all() and (masked["tsr_rank"] == 2.0).all()  # (3+1)/2
    assert g["runner_rpr"].tolist() == [100.0, 90.0, -1.0]  # input untouched
