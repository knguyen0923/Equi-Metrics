"""Diagnose the race-id / horse-id row-alignment bug in the training data.

Usage (from backend/):
    .venv/bin/python -m scripts.check_data_alignment                      # shipped test_races.csv
    .venv/bin/python -m scripts.check_data_alignment ../ml-models/clean_data.csv

Background (docs/data-alignment-bug.md): in Equi_Metrics.ipynb, cell 88
copies race_race_id and runner_horse_id into model_df with
`df.loc[model_df.index, col]` after cell 62 re-sorted df by date and reset
its index, so each runner row got another row's ids. The race attributes,
jockey, trainer, odds and finishing position on a row are consistent; the
race id, horse name, pedigree, Elo and within-race ranks are not.

The symptom this measures: if race ids were right, finishing positions
within a race would run 1..n with one winner. Compare grouping by the race
id against grouping by what the row says about the race (date, course,
distance, class, going). After a correct rebuild, the race-id grouping
should be at least as clean as the attribute grouping.
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

TEST_RACES_CSV = Path(__file__).resolve().parent.parent / "app" / "ml" / "data" / "test_races.csv"

BY_ID = ["race_race_id", "race_date"]
BY_ATTRIBUTES = ["race_date", "race_course", "race_dist_meters", "race_class", "race_going"]


def _positions_are_clean(positions: pd.Series) -> bool:
    values = sorted(int(p) for p in positions.dropna())
    return values == list(range(1, len(values) + 1))


def grouping_stats(df: pd.DataFrame, keys: list[str]) -> dict:
    groups = df.groupby(keys, dropna=False)
    winners = groups["winner"].sum()
    return {
        "groups": int(groups.ngroups),
        "mean_size": float(groups.size().mean()),
        "one_winner": float((winners == 1).mean()),
        "clean_positions": float(groups["runner_position"].apply(_positions_are_clean).mean()),
    }


def alignment_report(df: pd.DataFrame) -> dict:
    df = df.copy()
    df["race_date"] = pd.to_datetime(df["race_date"], errors="coerce")
    by_id = df.groupby(BY_ID)
    return {
        "rows": len(df),
        "race_ids_with_several_courses": float((by_id["race_course"].nunique() > 1).mean()),
        "by_race_id": grouping_stats(df, BY_ID),
        "by_race_attributes": grouping_stats(df, BY_ATTRIBUTES),
    }


def format_report(report: dict) -> str:
    def line(name, s):
        return (
            f"{name:<20} {s['groups']:>7,} groups, mean {s['mean_size']:.1f} runners, "
            f"{100 * s['one_winner']:.1f}% one winner, {100 * s['clean_positions']:.1f}% positions 1..n"
        )

    return "\n".join(
        [
            f"{report['rows']:,} rows; {100 * report['race_ids_with_several_courses']:.1f}% of race ids span several courses",
            line("by race id + date", report["by_race_id"]),
            line("by race attributes", report["by_race_attributes"]),
        ]
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check race-id alignment in the race data")
    parser.add_argument("csv", nargs="?", type=Path, default=TEST_RACES_CSV)
    args = parser.parse_args(argv)
    print(format_report(alignment_report(pd.read_csv(args.csv, low_memory=False))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
