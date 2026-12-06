"""Short, display-ready labels for the data behind a verified reason, e.g.
"Elo 1,642 · highest in field". Used by the race preview endpoint so the
frontend can show what each claim rests on without knowing field names."""

from app.llm.preview import Comparison, Reason

FIELD_LABELS = {
    "model_rank": "Model rank",
    "win_probability": "Model win chance",
    "horse_elo_before": "Elo",
    "pedigree_score": "Pedigree score",
    "sire_win_rate": "Sire win rate",
    "dam_win_rate": "Dam win rate",
    "damsire_win_rate": "Damsire win rate",
    "runner_age": "Age",
    "runner_sex": "Sex",
    "runner_weight_lbs": "Weight (lbs)",
    "runner_draw": "Draw",
    "runner_headgear": "Headgear",
    "runner_or": "Official rating",
    "runner_sp_dec": "Starting price (decimal)",
    "runner_jockey": "Jockey",
    "runner_trainer": "Trainer",
    "jockey_rides": "Jockey rides",
    "jockey_wins": "Jockey wins",
    "jockey_win_rate": "Jockey win rate",
    "trainer_runs": "Trainer runs",
    "trainer_wins": "Trainer wins",
    "trainer_win_rate": "Trainer win rate",
    "course": "Course",
    "going": "Going",
    "race_class": "Class",
    "region": "Region",
    "surface": "Surface",
    "distance_category": "Distance",
}

_WHOLE_NUMBER_FIELDS = {"horse_elo_before", "jockey_rides", "jockey_wins", "trainer_runs", "trainer_wins", "runner_draw"}


def _number(value: float, places: int) -> str:
    text = f"{value:,.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _format_value(field: str, value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if not isinstance(value, (int, float)):
        return str(value)
    if field == "win_probability":
        return f"{_number(value, 0)}%"
    if field.endswith("_win_rate"):
        return f"{_number(value * 100, 1)}%"
    if field in _WHOLE_NUMBER_FIELDS:
        return _number(round(value), 0)
    return _number(value, 1)


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _comparison(c: Comparison) -> str:
    where = "in field" if c.scope == "field" else "among picks"
    if c.kind == "rank":
        return f"{_ordinal(c.rank)} {where}"
    return f"{c.kind} {where}"


_CITED = object()


def evidence(reason: Reason, data_value=_CITED, qualifier: str | None = None) -> str:
    """`data_value` should be the verified value from the data (see
    validate.data_for); the cited value is only a fallback, since the LLM may
    cite a rate as a percentage or a number as a string."""
    label = FIELD_LABELS.get(reason.field, reason.field)
    value = reason.value if data_value is _CITED else data_value
    text = f"{label} {_format_value(reason.field, value)}"
    if qualifier:
        text += f" ({qualifier})"
    if reason.comparison is not None:
        text += f" · {_comparison(reason.comparison)}"
    return text
