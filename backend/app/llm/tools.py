"""Tools the race analyst agent can call: thin, validated wrappers over the
real model (app/ml/registry.py) and the shipped race data.

Every tool validates its arguments with a Pydantic model (extra keys
forbidden) and raises ToolError with a readable message on bad input, so the
agent can hand the error back to the LLM to fix. Outputs only ever contain
race-card-allowed columns: RPR/TSR and the other FORBIDDEN_COLUMNS never
leave this module (tests check every tool's output, including the card text).
"""

import difflib
import math
import re

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.llm.client import ToolSpec
from app.llm.race_card import FORBIDDEN_COLUMNS, RUNNER_COLUMNS, build_race_card
from app.ml import registry


class ToolError(Exception):
    """A tool call failed in a way the LLM can see and try to fix."""


# horse_elo_rank / horse_elo_vs_race_avg describe the horse's *original*
# race, so they would be stale (and misleading) in a custom field.
PROFILE_FIELDS = tuple(c for c in RUNNER_COLUMNS if c not in {"horse_elo_rank", "horse_elo_vs_race_avg"})
# Named as predict_field returns them (its "context" keys), so a reason can
# cite exactly the key it read.
CONTEXT_FIELDS = ("course", "going", "race_class", "region", "surface", "distance_category")
COMPUTED_FIELDS = (
    "model_rank",
    "win_probability",
    "jockey_rides",
    "jockey_wins",
    "jockey_win_rate",
    "trainer_runs",
    "trainer_wins",
    "trainer_win_rate",
)
CITABLE_FIELDS = frozenset(PROFILE_FIELDS + CONTEXT_FIELDS + COMPUTED_FIELDS) - FORBIDDEN_COLUMNS

_NONPOSITIVE_IS_MISSING = {"runner_or", "runner_sp_dec"}


def _clean(column: str, value):
    """JSON-safe value: NaN and the data's "no value" markers become None."""
    if value is None:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if column in _NONPOSITIVE_IS_MISSING and value <= 0:
            return None
        return round(value, 3)
    if isinstance(value, int) and column in _NONPOSITIVE_IS_MISSING and value <= 0:
        return None
    return value


def _profile_fields(profile_id: int) -> dict:
    row = registry.races_frame().loc[profile_id]
    return {column: _clean(column, row[column]) for column in PROFILE_FIELDS}


# --- Argument models -----------------------------------------------------------


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RaceContext(_Args):
    course: str
    going: str
    race_class: str
    region: str = Field(description="Must be the region the course is in.")
    surface: str
    distance_category: str

    @model_validator(mode="after")
    def _known_values(self):
        options = registry.get_race_context_options()
        checks = [
            ("course", self.course, options["courses"]),
            ("going", self.going, options["goings"]),
            ("race_class", self.race_class, options["classes"]),
            ("surface", self.surface, options["surfaces"]),
            ("distance_category", self.distance_category, options["distanceCategories"]),
        ]
        for name, value, allowed in checks:
            if value not in allowed:
                shown = ", ".join(allowed[:12]) + (", ..." if len(allowed) > 12 else "")
                raise ValueError(f"{name} {value!r} is not a known value (known: {shown})")
        expected_region = options["courseRegions"][self.course]
        if self.region != expected_region:
            raise ValueError(f"region {self.region!r} does not match course {self.course!r}; use {expected_region!r}")
        return self


class PredictFieldArgs(_Args):
    context: RaceContext
    profile_ids: list[int] = Field(min_length=3, max_length=40, description="Profile ids of the horses in the field.")


class RaceCardArgs(_Args):
    race_key: str = Field(description="A historical race key, e.g. 'rac_11722321_2026-03-21'.")


class HorseProfileArgs(_Args):
    name: str = Field(min_length=2, description="Full or partial horse name, case-insensitive.")


class PeopleStatsArgs(_Args):
    name: str = Field(min_length=2, description="Jockey or trainer name, case-insensitive.")
    surface: str | None = None
    distance_category: str | None = None

    @model_validator(mode="after")
    def _known_filters(self):
        options = registry.get_race_context_options()
        if self.surface is not None and self.surface not in options["surfaces"]:
            raise ValueError(f"surface {self.surface!r} is not a known value (known: {', '.join(options['surfaces'])})")
        if self.distance_category is not None and self.distance_category not in options["distanceCategories"]:
            raise ValueError(
                f"distance_category {self.distance_category!r} is not a known value "
                f"(known: {', '.join(options['distanceCategories'])})"
            )
        return self


# --- Tools -------------------------------------------------------------------


def predict_field(args: PredictFieldArgs) -> dict:
    context = args.context.model_dump()
    results = registry.predict_custom(context, args.profile_ids)  # ValueError -> ToolError in execute
    names = registry.races_frame().loc[args.profile_ids, "runner_horse"].tolist()
    if len(set(names)) != len(names):
        raise ValueError("The same horse was selected twice (two profile ids for one horse)")
    name_to_id = dict(zip(names, args.profile_ids))
    ranking = [
        {
            "model_rank": r.predictedRank,
            "horse": r.horse,
            "profile_id": int(name_to_id[r.horse]),
            "win_probability": r.probability,
            **_profile_fields(name_to_id[r.horse]),
        }
        for r in results
    ]
    return {"context": context, "ranking": ranking}


def get_race_card(args: RaceCardArgs) -> dict:
    df = registry.races_frame()
    race = df[df["race_key"] == args.race_key]
    if race.empty:
        raise ValueError(f"unknown race_key {args.race_key!r}")
    return {"race_key": args.race_key, "card": build_race_card(race).text}


def horse_profile(args: HorseProfileArgs) -> dict:
    matches = registry.search_horses(search=re.escape(args.name), limit=5)
    if not matches:
        raise ValueError(f"no horse matching {args.name!r}")
    return {
        "matches": [
            {
                "profile_id": m["profileId"],
                "horse": m["horse"],
                "last_course": m["lastCourse"],
                "last_date": m["lastDate"],
                **_profile_fields(m["profileId"]),
            }
            for m in matches
        ]
    }


def _people_index() -> dict[str, str]:
    df = registry.races_frame()
    names = set(df["runner_jockey"].dropna()) | set(df["runner_trainer"].dropna())
    return {str(n).strip().lower(): str(n) for n in names}


_PEOPLE = _people_index()


def _rate(rows, prefix: str, count_label: str) -> dict:
    count = len(rows)
    wins = int(rows["winner"].sum())
    return {
        f"{prefix}_{count_label}": count,
        f"{prefix}_wins": wins,
        f"{prefix}_win_rate": round(wins / count, 3) if count else None,
    }


def jockey_trainer_stats(args: PeopleStatsArgs) -> dict:
    """Win stats over test_races.csv. For a question about one historical race
    these include that race's own result; custom fields are unaffected."""
    canonical = _PEOPLE.get(args.name.strip().lower())
    if canonical is None:
        close = difflib.get_close_matches(args.name.strip().lower(), list(_PEOPLE), n=3, cutoff=0.75)
        hint = f"; did you mean: {', '.join(_PEOPLE[c] for c in close)}?" if close else ""
        raise ValueError(f"no jockey or trainer named {args.name!r}{hint}")

    df = registry.races_frame()
    if args.surface is not None:
        df = df[df["race_surface"] == args.surface]
    if args.distance_category is not None:
        df = df[df["distance_category"] == args.distance_category]
    as_jockey = df[df["runner_jockey"] == canonical]
    as_trainer = df[df["runner_trainer"] == canonical]
    full = registry.races_frame()
    return {
        "name": canonical,
        "filters": {"surface": args.surface, "distance_category": args.distance_category},
        "jockey": _rate(as_jockey, "jockey", "rides") if (full["runner_jockey"] == canonical).any() else None,
        "trainer": _rate(as_trainer, "trainer", "runs") if (full["runner_trainer"] == canonical).any() else None,
    }


_TOOLS = {
    "predict_field": (
        PredictFieldArgs,
        predict_field,
        "Run the trained XGBRanker model on a custom field and return its full ranking: model_rank, "
        "win_probability (percent) and each horse's profile fields. This is the only source of predictions.",
    ),
    "get_race_card": (
        RaceCardArgs,
        get_race_card,
        "Return the pre-race card of a historical race from the held-out data.",
    ),
    "horse_profile": (
        HorseProfileArgs,
        horse_profile,
        "Look up horses by name and return up to 5 matches with their profile fields "
        "(from each horse's most recent run).",
    ),
    "jockey_trainer_stats": (
        PeopleStatsArgs,
        jockey_trainer_stats,
        "Rides/runs, wins and win rate for a jockey or trainer over the held-out races, "
        "optionally filtered by surface and distance_category.",
    ),
}


def _inline_refs(schema: dict) -> dict:
    defs = schema.get("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


TOOL_SPECS = [
    ToolSpec(name=name, description=description, parameters=_inline_refs(model.model_json_schema()))
    for name, (model, _, description) in _TOOLS.items()
]


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors():
        location = ".".join(str(p) for p in error["loc"]) or "arguments"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)


def execute(name: str, arguments: dict) -> dict:
    if name not in _TOOLS:
        raise ToolError(f"unknown tool {name!r}; available: {', '.join(_TOOLS)}")
    model, function, _ = _TOOLS[name]
    try:
        args = model.model_validate(arguments)
    except ValidationError as exc:
        raise ToolError(f"invalid arguments for {name}: {_format_validation_error(exc)}") from None
    try:
        return function(args)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
