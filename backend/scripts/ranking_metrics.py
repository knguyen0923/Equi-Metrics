"""Ranking metrics and simple baselines over race DataFrames.

Pure functions, no model or network access, so Phase 1's LLM benchmark can
reuse exactly the same scoring as the XGBRanker baseline.
"""

import math

import pandas as pd


def top1(ranked: list[str], winner: str) -> bool:
    return bool(ranked) and ranked[0] == winner


def ndcg_at_k(ranked: list[str], relevance: dict[str, float], k: int = 3) -> float:
    dcg = sum(relevance.get(name, 0.0) / math.log2(i + 2) for i, name in enumerate(ranked[:k]))
    ideal = sorted(relevance.values(), reverse=True)[:k]
    idcg = sum(rel / math.log2(i + 2) for i, rel in enumerate(ideal))
    return dcg / idcg if idcg > 0 else 0.0


def single_winner_races(df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """Races with exactly one winner (dead heats and winnerless races are
    dropped), matching the notebook's evaluation set."""
    races = []
    for key, group in df.groupby("race_key", sort=True):
        if (group["winner"] == 1).sum() == 1:
            races.append((key, group.reset_index(drop=True)))
    return races


def rank_by_column(race_df: pd.DataFrame, column: str, ascending: bool) -> list[str] | None:
    """Rank runners by one column. Values <= 0 are this data's "missing"
    sentinel (-1 for ratings, 0 for no price) and sort last; ties keep row
    order. None when no runner has a valid value."""
    valid_mask = race_df[column] > 0
    if not valid_mask.any():
        return None
    valid = race_df[valid_mask].sort_values(column, ascending=ascending, kind="stable")
    rest = race_df[~valid_mask]
    return valid["runner_horse"].tolist() + rest["runner_horse"].tolist()


def evaluate(races, rank_fn) -> dict:
    """Mean Top-1 and NDCG@3 (binary relevance: the winner) over races.

    rank_fn(race_df) returns horse names best-first, or None to exclude the
    race (e.g. no usable price for the favorite baseline)."""
    counted = hits = excluded = 0
    ndcg_total = 0.0
    for _, race_df in races:
        winner = race_df.loc[race_df["winner"] == 1, "runner_horse"].iloc[0]
        ranked = rank_fn(race_df)
        if ranked is None:
            excluded += 1
            continue
        counted += 1
        hits += top1(ranked, winner)
        ndcg_total += ndcg_at_k(ranked, {winner: 1.0}, k=3)
    return {
        "races": counted,
        "excluded": excluded,
        "top1": hits / counted if counted else 0.0,
        "ndcg3": ndcg_total / counted if counted else 0.0,
    }
