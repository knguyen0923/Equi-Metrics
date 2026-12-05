"""Baseline ranking accuracy over the historical races in test_races.csv.

Usage (from backend/):
    .venv/bin/python -m scripts.eval_ranker
    .venv/bin/python -m scripts.eval_ranker --mask-ratings

Reports Top-1 and NDCG@3 for XGBRanker, the market favorite (lowest
runner_sp_dec), and single-column rankings by RPR / TSR / official rating.

--mask-ratings is an *approximate* ablation: RPR/TSR (Racing Post performance
ratings) look like post-race values for the same race, so it hides them from
XGBRanker (ratings -> -1 sentinel, *_missing -> 1, rating ranks -> field
average) to estimate how much of the accuracy depends on them. The model was
never trained on an all-missing field, so read it as indicative only.
"""

import argparse
from pathlib import Path

import pandas as pd

from scripts.ranking_metrics import evaluate, rank_by_column, single_winner_races

DATA_PATH = Path(__file__).resolve().parent.parent / "app" / "ml" / "data" / "test_races.csv"


def mask_ratings(race_df: pd.DataFrame) -> pd.DataFrame:
    masked = race_df.copy()
    masked["runner_rpr"] = -1.0
    masked["runner_tsr"] = -1.0
    masked["rpr_missing"] = 1
    masked["tsr_missing"] = 1
    neutral_rank = (len(masked) + 1) / 2
    masked["rpr_rank"] = neutral_rank
    masked["tsr_rank"] = neutral_rank
    return masked


def _print_row(label: str, result: dict) -> None:
    print(
        f"{label:<34} races={result['races']:>5}  excluded={result['excluded']:>4}  "
        f"top1={result['top1']:.1%}  ndcg@3={result['ndcg3']:.3f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mask-ratings", action="store_true", help="approximate ablation of RPR/TSR for XGBRanker")
    parser.add_argument("--limit", type=int, default=None, help="only the first N single-winner races")
    args = parser.parse_args()

    from app.ml import registry  # heavy import (loads the model); keep out of module scope

    df = pd.read_csv(DATA_PATH, low_memory=False)
    races = single_winner_races(df)
    if args.limit:
        races = races[: args.limit]
    print(f"{len(races)} single-winner races (of {df['race_key'].nunique()} total)\n")

    def xgb_rank(race_df: pd.DataFrame) -> list[str]:
        frame = mask_ratings(race_df) if args.mask_ratings else race_df
        return [result.horse for result in registry._score_and_rank(frame)]

    label = "XGBRanker (ratings masked)" if args.mask_ratings else "XGBRanker"
    _print_row(label, evaluate(races, xgb_rank))
    _print_row("Favorite (lowest runner_sp_dec)", evaluate(races, lambda g: rank_by_column(g, "runner_sp_dec", True)))
    _print_row("Highest runner_rpr", evaluate(races, lambda g: rank_by_column(g, "runner_rpr", False)))
    _print_row("Highest runner_tsr", evaluate(races, lambda g: rank_by_column(g, "runner_tsr", False)))
    _print_row("Highest runner_or", evaluate(races, lambda g: rank_by_column(g, "runner_or", False)))


if __name__ == "__main__":
    main()
