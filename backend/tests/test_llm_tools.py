import json

import pytest

from app.llm import tools
from app.llm.race_card import FORBIDDEN_COLUMNS
from app.llm.tools import CITABLE_FIELDS, TOOL_SPECS, ToolError, execute
from app.ml import registry


def context():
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


def profile_ids(count=4):
    return [h["profileId"] for h in registry.search_horses(limit=count)]


def all_keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from all_keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from all_keys(inner)


def a_jockey():
    return registry.races_frame()["runner_jockey"].value_counts().index[0]


# --- predict_field -----------------------------------------------------------


def test_predict_field_ranks_every_horse_with_profile_ids_and_fields():
    ids = profile_ids(5)
    out = execute("predict_field", {"context": context(), "profile_ids": ids})
    ranking = out["ranking"]
    assert [r["model_rank"] for r in ranking] == [1, 2, 3, 4, 5]
    assert sorted(r["profile_id"] for r in ranking) == sorted(ids)
    names = {h["profileId"]: h["horse"] for h in registry.search_horses(limit=5)}
    assert all(names[r["profile_id"]] == r["horse"] for r in ranking)
    assert all(0 <= r["win_probability"] <= 100 for r in ranking)
    assert all(field in ranking[0] for field in tools.PROFILE_FIELDS)
    assert out["context"] == context()


def test_predict_field_matches_the_registry_ranking():
    ids = profile_ids(6)
    out = execute("predict_field", {"context": context(), "profile_ids": ids})
    expected = [r.horse for r in registry.predict_custom(context(), ids)]
    assert [r["horse"] for r in out["ranking"]] == expected


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda a: a["context"].update(course="Nowhere Park"), "course"),
        (lambda a: a["context"].update(surface="Sand"), "surface"),
        (lambda a: a.update(extra=1), "extra"),
        (lambda a: a.update(profile_ids=a["profile_ids"][:2]), "profile_ids"),
        (lambda a: a.update(profile_ids=[a["profile_ids"][0]] * 3), "twice"),
        (lambda a: a.update(profile_ids=[1, 2, 999_999_999]), "Unknown horse profile id"),
        (lambda a: a["context"].pop("going"), "going"),
    ],
)
def test_predict_field_rejects_bad_arguments_with_a_readable_error(change, message):
    args = {"context": context(), "profile_ids": profile_ids(4)}
    change(args)
    with pytest.raises(ToolError, match=message):
        execute("predict_field", args)


def test_predict_field_rejects_a_region_that_does_not_match_the_course():
    options = registry.get_race_context_options()
    ctx = context()
    ctx["region"] = next(r for r in options["regions"] if r != ctx["region"])
    with pytest.raises(ToolError, match="region"):
        execute("predict_field", {"context": ctx, "profile_ids": profile_ids(3)})


# --- other tools -------------------------------------------------------------


def test_get_race_card_returns_card_text_for_a_real_race():
    key = registry.races_frame()["race_key"].iloc[0]
    out = execute("get_race_card", {"race_key": key})
    assert out["race_key"] == key and "runners=" in out["card"]
    for column in FORBIDDEN_COLUMNS:
        assert f"{column}=" not in out["card"]
    with pytest.raises(ToolError, match="race_key"):
        execute("get_race_card", {"race_key": "rac_nope"})


def test_horse_profile_finds_by_substring_and_errors_on_no_match():
    name = registry.search_horses(limit=1)[0]["horse"]
    out = execute("horse_profile", {"name": name[:5].lower()})
    assert any(m["horse"] == name for m in out["matches"]) and len(out["matches"]) <= 5
    assert "profile_id" in out["matches"][0] and "horse_elo_before" in out["matches"][0]
    with pytest.raises(ToolError, match="no horse"):
        execute("horse_profile", {"name": "zzqqxx no such horse"})


def test_jockey_trainer_stats_counts_rides_and_wins():
    df = registry.races_frame()
    jockey = a_jockey()
    out = execute("jockey_trainer_stats", {"name": jockey.upper()})
    rides = df[df["runner_jockey"] == jockey]
    assert out["jockey"] == {
        "jockey_rides": len(rides),
        "jockey_wins": int(rides["winner"].sum()),
        "jockey_win_rate": round(rides["winner"].mean(), 3),
    }
    assert out["name"] == jockey


def test_jockey_trainer_stats_applies_filters_and_validates_them():
    df = registry.races_frame()
    jockey = a_jockey()
    surface = df[df["runner_jockey"] == jockey]["race_surface"].mode().iloc[0]
    out = execute("jockey_trainer_stats", {"name": jockey, "surface": surface})
    expected = df[(df["runner_jockey"] == jockey) & (df["race_surface"] == surface)]
    assert out["jockey"]["jockey_rides"] == len(expected)
    assert out["filters"] == {"surface": surface, "distance_category": None}
    with pytest.raises(ToolError, match="surface"):
        execute("jockey_trainer_stats", {"name": jockey, "surface": "Sand"})


def test_jockey_trainer_stats_suggests_close_names_on_no_match():
    jockey = a_jockey()
    with pytest.raises(ToolError, match="did you mean") as info:
        execute("jockey_trainer_stats", {"name": jockey[:-1] + "x"})
    assert jockey in str(info.value)


def test_unknown_tool_and_unparsed_arguments_are_tool_errors():
    with pytest.raises(ToolError, match="unknown tool"):
        execute("rank_it_myself", {})
    with pytest.raises(ToolError, match="_unparsed"):
        execute("horse_profile", {"_unparsed": "{bad"})


# --- leakage and spec shape ----------------------------------------------------


def test_no_tool_output_contains_a_forbidden_column():
    name = registry.search_horses(limit=1)[0]["horse"]
    outputs = [
        execute("predict_field", {"context": context(), "profile_ids": profile_ids(5)}),
        execute("horse_profile", {"name": name}),
        execute("jockey_trainer_stats", {"name": a_jockey()}),
    ]
    for out in outputs:
        assert not set(all_keys(out)) & FORBIDDEN_COLUMNS
        json.dumps(out, allow_nan=False)  # NaN must have become None


def test_citable_fields_never_include_forbidden_columns():
    assert not CITABLE_FIELDS & FORBIDDEN_COLUMNS
    assert {"model_rank", "win_probability", "horse_elo_before", "jockey_win_rate"} <= CITABLE_FIELDS
    assert "horse_elo_vs_race_avg" not in CITABLE_FIELDS  # stale in a custom field


def test_tool_specs_cover_every_tool_without_refs():
    assert [s.name for s in TOOL_SPECS] == ["predict_field", "get_race_card", "horse_profile", "jockey_trainer_stats"]
    for spec in TOOL_SPECS:
        text = json.dumps(spec.parameters)
        assert "$ref" not in text and "$defs" not in text
        assert spec.parameters["type"] == "object" and spec.description
    predict = TOOL_SPECS[0].parameters
    assert predict["properties"]["context"]["properties"]["course"]["type"] == "string"


def test_every_value_predict_field_returns_is_citable_under_its_own_key():
    out = execute("predict_field", {"context": context(), "profile_ids": profile_ids(3)})
    keys = set(out["context"]) | (set(out["ranking"][0]) - {"horse", "profile_id"})
    assert keys <= CITABLE_FIELDS, keys - CITABLE_FIELDS


def test_get_race_card_text_names_no_forbidden_column():
    df = registry.races_frame()
    for key in df["race_key"].drop_duplicates().head(20):
        card = execute("get_race_card", {"race_key": key})["card"]
        assert not any(column in card for column in FORBIDDEN_COLUMNS)
