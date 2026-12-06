import pytest
from pydantic import ValidationError

from app.llm.preview import Comparison, Pick, RacePreview, Reason
from app.llm.tools import execute
from app.llm.validate import FieldFacts, build_facts, prune, validate_preview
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


@pytest.fixture(scope="module")
def facts():
    ids = [h["profileId"] for h in registry.search_horses(limit=6)]
    ranking = execute("predict_field", {"context": context(), "profile_ids": ids})["ranking"]
    return build_facts(context(), ranking)


def reason(field, value, claim="A fact.", comparison=None):
    return Reason(claim=claim, field=field, value=value, comparison=comparison)


def pick_for(row, *reasons, rank=None, horse=None):
    return Pick(
        horse=horse or row["horse"],
        model_rank=rank or row["model_rank"],
        reasons=list(reasons) or [reason("win_probability", row["win_probability"])],
    )


def check(facts, *picks):
    return validate_preview(RacePreview(picks=list(picks), summary="s"), facts)


def assert_caught(report, *fragments):
    assert not report.ok and report.unsupported_claims >= 1
    text = " | ".join(report.errors)
    for fragment in fragments:
        assert fragment in text, (fragment, report.errors)


# --- planted errors (roadmap) -----------------------------------------------------


def test_planted_wrong_elo_is_caught(facts):
    row = facts.ranking[0]
    _, report = check(facts, pick_for(row, reason("horse_elo_before", row["horse_elo_before"] + 100)))
    assert_caught(report, "horse_elo_before", "in the data")


def test_planted_invented_horse_is_caught(facts):
    _, report = check(facts, pick_for(facts.ranking[0], horse="Invented Horse (GB)"))
    assert_caught(report, "not in this field")


def test_planted_wrong_rank_is_caught(facts):
    row = facts.ranking[0]
    _, report = check(facts, pick_for(row, rank=row["model_rank"] + 1))
    assert_caught(report, "model_rank")


def test_planted_invented_column_is_caught(facts):
    _, report = check(facts, pick_for(facts.ranking[0], reason("speed_figure", 101)))
    assert_caught(report, "not a citable field")


def test_planted_forbidden_column_is_caught(facts):
    _, report = check(facts, pick_for(facts.ranking[0], reason("runner_rpr", 120)))
    assert_caught(report, "post-race")


def test_planted_false_highest_comparison_is_caught(facts):
    lowest = min(facts.ranking, key=lambda r: r["horse_elo_before"])
    claim = reason("horse_elo_before", lowest["horse_elo_before"], comparison=Comparison(kind="highest"))
    _, report = check(facts, pick_for(lowest, claim))
    assert_caught(report, "not the highest horse_elo_before")


def test_planted_wrong_rank_comparison_is_caught(facts):
    ordered = sorted(facts.ranking, key=lambda r: -r["horse_elo_before"])
    second = ordered[1]
    claim = reason("horse_elo_before", second["horse_elo_before"], comparison=Comparison(kind="rank", rank=1))
    _, report = check(facts, pick_for(second, claim))
    assert_caught(report, "is rank 2")


def test_planted_undeclared_comparison_is_caught(facts):
    row = facts.ranking[0]
    claim = reason("pedigree_score", row["pedigree_score"], claim="Best pedigree in the race.")
    _, report = check(facts, pick_for(row, claim))
    assert_caught(report, "makes a comparison")


def test_planted_wrong_jockey_win_rate_is_caught(facts):
    row = facts.ranking[0]
    _, report = check(facts, pick_for(row, reason("jockey_win_rate", 0.987)))
    assert_caught(report, "jockey_win_rate", row["runner_jockey"])


# --- accepted ------------------------------------------------------------------


def test_a_correct_preview_passes_and_counts_every_claim(facts):
    picks = [
        pick_for(r, reason("win_probability", r["win_probability"]), reason("runner_jockey", r["runner_jockey"]))
        for r in facts.ranking[:3]
    ]
    _, report = check(facts, *picks)
    assert report.ok and report.errors == []
    assert (report.total_claims, report.unsupported_claims) == (6, 0)


def test_rounded_numbers_percent_win_rates_and_filtered_stats_are_accepted(facts):
    row = facts.ranking[0]
    unfiltered = execute("jockey_trainer_stats", {"name": row["runner_jockey"]})["jockey"]
    on_surface = execute("jockey_trainer_stats", {"name": row["runner_jockey"], "surface": context()["surface"]})["jockey"]
    reasons = [
        reason("horse_elo_before", round(row["horse_elo_before"], 1)),
        reason("jockey_win_rate", round(unfiltered["jockey_win_rate"] * 100, 1)),
        reason("jockey_rides", on_surface["jockey_rides"]),
        reason("going", context()["going"].lower()),
        reason("model_rank", row["model_rank"], claim="The model's top pick."),
    ]
    _, report = check(facts, pick_for(row, *reasons))
    assert report.ok, report.errors


# --- comparison semantics on a hand-made field -------------------------------------


def toy_facts():
    rows = [
        {"horse": "Alpha (GB)", "model_rank": 1, "win_probability": 50, "horse_elo_before": 1600.0, "runner_sex": "g"},
        {"horse": "Beta", "model_rank": 2, "win_probability": 30, "horse_elo_before": 1600.0, "runner_sex": "f"},
        {"horse": "Gamma", "model_rank": 3, "win_probability": 15, "horse_elo_before": 1500.0, "runner_sex": "c"},
        {"horse": "Delta", "model_rank": 4, "win_probability": 5, "horse_elo_before": None, "runner_sex": "g"},
    ]
    return FieldFacts(context=context(), ranking=rows)


def elo(row, kind, scope="field", rank=None, value="same"):
    value = row["horse_elo_before"] if value == "same" else value
    return reason("horse_elo_before", value, comparison=Comparison(kind=kind, scope=scope, rank=rank))


def test_ties_share_the_better_rank_and_missing_values_are_excluded():
    f = toy_facts()
    alpha, beta, gamma, delta = f.ranking
    ok_cases = [
        pick_for(alpha, elo(alpha, "highest")),
        pick_for(beta, elo(beta, "highest"), elo(beta, "rank", rank=1)),
        pick_for(gamma, elo(gamma, "lowest"), elo(gamma, "rank", rank=3)),
    ]
    _, report = validate_preview(RacePreview(picks=ok_cases, summary="s"), f)
    assert report.ok, report.errors
    _, report = check(f, pick_for(gamma, elo(gamma, "rank", rank=2)))
    assert_caught(report, "is rank 3")
    _, report = check(f, pick_for(delta, elo(delta, "highest")))
    assert_caught(report, "no horse_elo_before value")


def test_picks_scope_compares_only_against_the_picked_horses():
    f = toy_facts()
    _, beta, gamma, delta = f.ranking
    # Gamma is the highest among picks Gamma + Delta (Delta has no value) but not in the field.
    _, report = check(f, pick_for(gamma, elo(gamma, "highest", scope="picks")), pick_for(delta))
    assert report.ok, report.errors
    _, report = check(f, pick_for(gamma, elo(gamma, "highest", scope="field")), pick_for(delta))
    assert_caught(report, "not the highest horse_elo_before in the field")
    _, report = check(f, pick_for(beta), pick_for(gamma, elo(gamma, "highest", scope="picks")))
    assert_caught(report, "not the highest horse_elo_before in the picks")


def test_comparisons_need_a_numeric_field():
    f = toy_facts()
    alpha = f.ranking[0]
    claim = reason("runner_sex", "g", comparison=Comparison(kind="highest"))
    _, report = check(f, pick_for(alpha, claim))
    assert_caught(report, "not numeric")


def test_comparison_schema_requires_rank_only_for_rank_kind():
    Comparison(kind="rank", rank=2)
    with pytest.raises(ValidationError):
        Comparison(kind="rank")
    with pytest.raises(ValidationError):
        Comparison(kind="highest", rank=2)


def test_missing_data_can_be_cited_as_null_and_suffixless_names_are_normalized():
    f = toy_facts()
    delta, alpha = f.ranking[3], f.ranking[0]
    fixed, report = check(
        f,
        pick_for(alpha, reason("horse_elo_before", 1600), horse="Alpha"),
        pick_for(delta, reason("horse_elo_before", None), reason("horse_elo_before", "n/a")),
    )
    assert report.ok, report.errors
    assert fixed.picks[0].horse == "Alpha (GB)"
    _, report = check(f, pick_for(delta, reason("horse_elo_before", 1500)))
    assert_caught(report, "in the data")


def test_a_pick_level_error_marks_all_its_reasons_unsupported():
    f = toy_facts()
    alpha = f.ranking[0]
    _, report = check(f, pick_for(alpha, reason("win_probability", 50), reason("horse_elo_before", 1600), rank=2))
    assert (report.total_claims, report.unsupported_claims) == (2, 2)
    assert [c.ok for c in report.checks] == [False, False]


# --- prune -------------------------------------------------------------------------


def test_prune_keeps_only_verified_claims_and_rewrites_the_summary():
    f = toy_facts()
    alpha, beta, gamma, _ = f.ranking
    preview = RacePreview(
        picks=[
            pick_for(alpha, reason("win_probability", 50)),
            pick_for(beta, reason("win_probability", 30), reason("horse_elo_before", 1700)),
            pick_for(gamma, rank=1),
        ],
        summary="Beta has the best Elo.",
    )
    fixed, report = validate_preview(preview, f)
    pruned = prune(fixed, report, f.ranking)
    assert [p.horse for p in pruned.picks] == ["Alpha (GB)", "Beta"]
    assert [r.field for r in pruned.picks[1].reasons] == ["win_probability"]
    assert pruned.summary == "The model ranks Alpha (GB) first (50%), Beta second (30%) and Gamma third (15%)."


def test_prune_returns_none_when_nothing_is_verified():
    f = toy_facts()
    preview = RacePreview(picks=[pick_for(f.ranking[0], reason("win_probability", 99))], summary="s")
    fixed, report = validate_preview(preview, f)
    assert prune(fixed, report, f.ranking) is None


# --- review fixes ------------------------------------------------------------------

from app.llm.validate import _value_matches  # noqa: E402


def test_numeric_tolerance_follows_the_cited_precision():
    assert not _value_matches("dam_win_rate", 1.0, 0.0)  # "100%" for a horse whose dam never won
    assert not _value_matches("dam_win_rate", 0.8, 0.0)
    assert not _value_matches("sire_win_rate", 0.11, 0.10)
    assert _value_matches("sire_win_rate", 17.4, 0.1736)  # percent, rounded
    assert _value_matches("sire_win_rate", 0.174, 0.1736)
    assert _value_matches("horse_elo_before", 1535, 1535.307)
    assert _value_matches("horse_elo_before", "1535.3", 1535.307)
    assert not _value_matches("horse_elo_before", 1540, 1535.307)
    assert not _value_matches("model_rank", True, 1)  # bools are not numbers


def people_facts():
    f = toy_facts()
    for row, person in zip(f.ranking, ["J1", "J2", "J3", "J4"]):
        row["runner_jockey"] = person
    rate = {"J1": 0.20, "J2": 0.10, "J3": 0.05, "J4": 0.15}
    for name, value in rate.items():
        on_surface = {"jockey_rides": 10, "jockey_wins": 1, "jockey_win_rate": 0.30 if name == "J3" else value}
        f._people[name] = [{"jockey_rides": 50, "jockey_wins": 5, "jockey_win_rate": value}, on_surface, None, None]
    return f


def test_comparisons_work_on_jockey_and_trainer_fields():
    f = people_facts()
    alpha, beta, gamma, _ = f.ranking
    rate = lambda row, value, **kw: reason("jockey_win_rate", value, comparison=Comparison(**kw))  # noqa: E731
    _, report = check(f, pick_for(alpha, rate(alpha, 0.20, kind="highest")))
    assert report.ok, report.errors
    # J3 is highest only in the surface-filtered stats, which is a consistent variant.
    _, report = check(f, pick_for(gamma, rate(gamma, 0.30, kind="highest")))
    assert report.ok, report.errors
    _, report = check(f, pick_for(beta, rate(beta, 0.10, kind="highest")))
    assert_caught(report, "not the highest jockey_win_rate")


def test_claim_text_must_agree_with_the_declared_comparison():
    f = toy_facts()
    alpha, beta, gamma, delta = f.ranking
    lowest_said_highest = reason("horse_elo_before", 1500, claim="Lowest Elo here.", comparison=Comparison(kind="highest"))
    _, report = check(f, pick_for(gamma, lowest_said_highest))
    assert_caught(report, "says lowest")
    field_said_picks = reason(
        "horse_elo_before", 1500, claim="Highest Elo in the field.", comparison=Comparison(kind="highest", scope="picks")
    )
    _, report = check(f, pick_for(gamma, field_said_picks), pick_for(delta))
    assert_caught(report, "whole field")
    wrong_ordinal = reason("horse_elo_before", 1500, claim="Second-best Elo.", comparison=Comparison(kind="rank", rank=3))
    _, report = check(f, pick_for(gamma, wrong_ordinal))
    assert_caught(report, "rank 2")


def test_comparison_wording_is_caught_in_more_forms():
    f = toy_facts()
    alpha = f.ranking[0]
    for claim in [
        "Alpha has a higher horse_elo_before than Beta.",
        "Higher Elo.",
        "Ahead of Beta on Elo.",
        "Tops the field on Elo.",
        "Outranks Gamma on Elo.",
    ]:
        _, report = check(f, pick_for(alpha, reason("horse_elo_before", 1600, claim=claim)))
        assert_caught(report, "makes a comparison")


def test_ordinary_wording_and_names_are_not_comparisons():
    f = toy_facts()
    f.ranking[0]["horse"] = "Top Star (IRE)"
    f.ranking[0]["runner_trainer"] = "Jim & Suzi Best"
    star = f.ranking[0]
    for claim in [
        "Elo after its most recent race.",
        "Rated on Elo rather than official rating.",
        "Top Star is trained by Jim & Suzi Best.",
        "The model's top pick has a 1600 Elo.",
    ]:
        _, report = check(f, pick_for(star, reason("horse_elo_before", 1600, claim=claim)))
        assert report.ok, (claim, report.errors)


def test_model_rank_claims_may_only_use_ranking_words():
    f = toy_facts()
    alpha, gamma = f.ranking[0], f.ranking[2]
    _, report = check(f, pick_for(alpha, reason("model_rank", 1, claim="The model's top pick.")))
    assert report.ok, report.errors
    sneaky = reason("model_rank", 3, claim="Ranked third, but with the highest Elo in the field.")
    _, report = check(f, pick_for(gamma, sneaky))
    assert_caught(report, "makes a comparison")
    _, report = check(f, pick_for(gamma, reason("model_rank", 3, claim="The top pick.")))
    assert_caught(report, "makes a comparison")  # "top pick" for a rank-3 horse
    declared = reason("model_rank", 1, claim="First.", comparison=Comparison(kind="highest"))
    _, report = check(f, pick_for(alpha, declared))
    assert_caught(report, "already a ranking")


def test_picks_scope_ignores_duplicate_and_invalid_picks():
    f = toy_facts()
    alpha, beta, gamma, _ = f.ranking
    second = elo(gamma, "rank", scope="picks", rank=2)
    _, report = check(f, pick_for(beta), pick_for(beta), pick_for(gamma, second))
    assert all(c.ok for c in report.checks if c.horse == "Gamma"), report.errors


def test_more_field_wide_phrases_conflict_with_picks_scope():
    f = toy_facts()
    gamma, delta = f.ranking[2], f.ranking[3]
    for claim in ["Highest Elo among all horses.", "Higher Elo than any other horse.", "Best Elo of its competitors."]:
        bad = reason("horse_elo_before", 1500, claim=claim, comparison=Comparison(kind="highest", scope="picks"))
        _, report = check(f, pick_for(gamma, bad), pick_for(delta))
        assert_caught(report, "whole field")


# --- Phase 4 review: the data behind a verified claim -------------------------------

from app.llm.validate import data_for  # noqa: E402


def test_data_for_returns_the_verified_data_value_not_the_cited_one():
    f = people_facts()
    alpha = f.ranking[0]
    assert data_for(f, alpha, "jockey_win_rate", 20.0) == (0.20, None)  # cited as a percentage
    assert data_for(f, alpha, "horse_elo_before", "1600") == (1600.0, None)
    assert data_for(f, alpha, "going", "good") == (context()["going"], None)


def test_data_for_names_the_filter_a_jockey_stat_came_from():
    f = people_facts()
    gamma = f.ranking[2]
    assert data_for(f, gamma, "jockey_win_rate", 0.30) == (0.30, context()["surface"])


def test_jockey_comparisons_only_use_the_variant_whose_value_was_cited():
    f = people_facts()
    gamma = f.ranking[2]
    # J3 is highest only in the surface-filtered stats (0.30); citing the
    # overall 0.05 and claiming "highest" must fail.
    cited_overall = reason("jockey_win_rate", 0.05, comparison=Comparison(kind="highest"))
    _, report = check(f, pick_for(gamma, cited_overall))
    assert_caught(report, "not the highest jockey_win_rate")
