import pandas as pd
import pytest

from app.llm.race_card import (
    ALLOWED_COLUMNS,
    FORBIDDEN_COLUMNS,
    IGNORED_COLUMNS,
    build_race_card,
)
from app.ml.registry import DATA_DIR

CSV_COLUMNS = list(pd.read_csv(DATA_DIR / "test_races.csv", nrows=1).columns)


@pytest.fixture(scope="module")
def one_race():
    df = pd.read_csv(DATA_DIR / "test_races.csv", low_memory=False)
    key = df["race_key"].iloc[0]
    return df[df["race_key"] == key].reset_index(drop=True)


def test_column_sets_partition_every_csv_column():
    allowed, forbidden, ignored = set(ALLOWED_COLUMNS), set(FORBIDDEN_COLUMNS), set(IGNORED_COLUMNS)
    assert not (allowed & forbidden) and not (allowed & ignored) and not (forbidden & ignored)
    assert allowed | forbidden | ignored == set(CSV_COLUMNS)  # a new column forces a decision


def test_result_and_post_race_columns_are_forbidden():
    for col in ("runner_position", "winner", "runner_bsp", "runner_rpr", "runner_tsr"):
        assert col in FORBIDDEN_COLUMNS


def test_card_contains_no_forbidden_column_or_result_value(one_race):
    card = build_race_card(one_race)
    for col in FORBIDDEN_COLUMNS:
        assert col not in card.text
    assert "winner" not in card.text and "position" not in card.text


def test_card_never_reads_forbidden_values(one_race):
    poisoned = one_race.copy()
    poisoned["runner_position"] = "LEAK_POSITION"
    poisoned["runner_rpr"] = 987654.0
    poisoned["runner_tsr"] = 876543.0
    poisoned["runner_bsp"] = 765432.0
    text = build_race_card(poisoned).text
    for token in ("LEAK_POSITION", "987654", "876543", "765432"):
        assert token not in text


def test_card_lists_every_runner_once(one_race):
    card = build_race_card(one_race)
    assert sorted(card.horses) == sorted(one_race["runner_horse"])
    for name in card.horses:
        assert card.text.count(f"{name}:") == 1


def test_row_order_does_not_depend_on_input_order(one_race):
    shuffled = one_race.sample(frac=1.0, random_state=1).reset_index(drop=True)
    assert build_race_card(one_race).text == build_race_card(shuffled).text


def test_anonymize_hides_names_and_maps_back(one_race):
    card = build_race_card(one_race, anonymize=True)
    for name in one_race["runner_horse"]:
        assert name not in card.text
    assert card.horses[0] == "Horse A"
    assert sorted(card.label_to_name.values()) == sorted(one_race["runner_horse"])


def test_sentinels_render_as_na():
    df = pd.DataFrame(
        {
            "runner_horse": ["A", "B"],
            "runner_or": [-1.0, 80.0],
            "runner_sp_dec": [0.0, 4.5],
            "runner_draw": [None, 2.0],
            "race_course": ["Ascot", "Ascot"],
        }
    )
    text = build_race_card(df).text
    assert "runner_or=n/a" in text and "runner_sp_dec=n/a" in text and "runner_draw=n/a" in text
    assert "runner_or=80.00" in text and "runner_sp_dec=4.50" in text


def _named(names):
    return pd.DataFrame({"runner_horse": names, "race_course": ["Ascot"] * len(names)})


def test_strip_country_suffix_shows_short_names_and_maps_back():
    card = build_race_card(_named(["Foo (GB)", "Bar (IRE)", "Baz"]), strip_country_suffix=True)
    assert sorted(card.horses) == ["Bar", "Baz", "Foo"]
    assert "(GB)" not in card.text and "(IRE)" not in card.text
    assert card.label_to_name["Foo"] == "Foo (GB)"


def test_strip_country_suffix_keeps_full_names_if_short_names_collide():
    card = build_race_card(_named(["Foo (GB)", "Foo (IRE)"]), strip_country_suffix=True)
    assert sorted(card.horses) == ["Foo (GB)", "Foo (IRE)"]


def test_anonymize_wins_over_strip():
    card = build_race_card(_named(["Foo (GB)", "Bar (IRE)"]), anonymize=True, strip_country_suffix=True)
    assert card.horses == ["Horse A", "Horse B"]
