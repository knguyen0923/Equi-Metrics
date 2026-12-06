"""Serialize one race into a compact text card for an LLM.

Every column of test_races.csv is classified into exactly one of three
sets (a test enforces the partition, so a new column forces a decision):

- ALLOWED: known before the race and safe to show.
- FORBIDDEN: results or post-race values. runner_rpr / runner_tsr (and
  their ranks and missing flags) are here because they beat the betting
  market's favorite by 15-20 points as a single feature, which means they
  almost certainly are the performance ratings *earned in this race* — see
  TAKEAWAYS.md. runner_bsp is the Betfair price at the off.
- IGNORED: IDs, derived or redundant columns, and aggregates whose
  provenance is unclear.

The card only ever reads ALLOWED columns, so a forbidden value cannot
reach the prompt even if a caller passes extra columns.
"""

import re
from dataclasses import dataclass

import pandas as pd

RACE_COLUMNS = (
    "race_date",
    "race_region",
    "race_course",
    "race_class",
    "race_going",
    "race_surface",
    "race_dist_meters",
    "distance_category",
)

RUNNER_COLUMNS = (
    "runner_age",
    "runner_sex",
    "runner_weight_lbs",
    "runner_draw",
    "runner_headgear",
    "runner_or",
    "runner_sp_dec",
    "runner_jockey",
    "runner_trainer",
    "horse_elo_before",
    "horse_elo_rank",
    "horse_elo_vs_race_avg",
    "sire_win_rate",
    "damsire_win_rate",
    "dam_win_rate",
    "pedigree_score",
)

ALLOWED_COLUMNS = ("runner_horse",) + RACE_COLUMNS + RUNNER_COLUMNS

FORBIDDEN_COLUMNS = frozenset(
    {
        "runner_position",
        "winner",
        "runner_bsp",
        "runner_rpr",
        "runner_tsr",
        "rpr_rank",
        "tsr_rank",
        "rpr_missing",
        "tsr_missing",
    }
)

IGNORED_COLUMNS = frozenset(
    {
        "race_race_id",
        "race_key",
        "sire_avg_rpr",
        "sire_avg_tsr",
        "sire_sample_size",
        "damsire_avg_rpr",
        "damsire_avg_tsr",
        "damsire_sample_size",
        "dam_avg_rpr",
        "dam_avg_tsr",
        "dam_sample_size",
        "elo_bucket",
        "pedigree_quartile",
        "or_rank",
        "elo_rank",
        "or_missing",
    }
)

# Columns where <= 0 means "no value" in this data (-1 official rating, 0 no price).
_NONPOSITIVE_IS_MISSING = {"runner_or", "runner_sp_dec"}


_COUNTRY_SUFFIX = re.compile(r"\s*\([A-Za-z]{2,4}\)$")


@dataclass(frozen=True)
class RaceCard:
    text: str
    horses: list[str]  # labels as they appear in the card, in card order
    label_to_name: dict[str, str]  # identity unless anonymized


def _format(column: str, value) -> str:
    if value is None or pd.isna(value):
        return "n/a"
    if column in _NONPOSITIVE_IS_MISSING and value <= 0:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _letters(index: int) -> str:
    # A..Z, then AA, AB, ... (fields larger than 26 are rare but exist)
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def build_race_card(
    race_df: pd.DataFrame, anonymize: bool = False, strip_country_suffix: bool = False
) -> RaceCard:
    """strip_country_suffix shows "Foo" instead of "Foo (GB)". Models tend to
    drop the suffix when answering, which strict name validation would count
    as an invented horse; label_to_name maps back to the real name. If
    stripping would make two names in the race identical, full names are kept."""
    df = race_df.copy()
    if "runner_draw" in df.columns:
        df = df.sort_values(["runner_draw", "runner_horse"], na_position="last", kind="stable")
    else:
        df = df.sort_values("runner_horse", kind="stable")
    df = df.reset_index(drop=True)

    race_cols = [c for c in RACE_COLUMNS if c in df.columns]
    runner_cols = [c for c in RUNNER_COLUMNS if c in df.columns]

    lines = [f"{col}={_format(col, df[col].iloc[0])}" for col in race_cols]
    lines.append(f"runners={len(df)}")
    lines.append("")

    names = [str(n) for n in df["runner_horse"]]
    short = [_COUNTRY_SUFFIX.sub("", n) for n in names]
    use_short = strip_country_suffix and len(set(short)) == len(short)

    label_to_name: dict[str, str] = {}
    labels: list[str] = []
    for i, name in enumerate(df["runner_horse"]):
        if anonymize:
            label = f"Horse {_letters(i)}"
        else:
            label = short[i] if use_short else str(name)
        label_to_name[label] = str(name)
        labels.append(label)
        fields = ", ".join(f"{col}={_format(col, df[col].iloc[i])}" for col in runner_cols)
        lines.append(f"{label}: {fields}")

    return RaceCard(text="\n".join(lines), horses=labels, label_to_name=label_to_name)
