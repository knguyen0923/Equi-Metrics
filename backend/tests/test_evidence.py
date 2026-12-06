import pytest

from app.llm.evidence import FIELD_LABELS, evidence
from app.llm.preview import Comparison, Reason
from app.llm.tools import CITABLE_FIELDS


def reason(field, value, **comparison):
    return Reason(claim="c", field=field, value=value, comparison=Comparison(**comparison) if comparison else None)


@pytest.mark.parametrize(
    "r, expected",
    [
        (reason("horse_elo_before", 1642.38, kind="highest"), "Elo 1,642 · highest in field"),
        (reason("jockey_win_rate", 0.185, kind="rank", scope="picks", rank=2), "Jockey win rate 18.5% · 2nd among picks"),
        (reason("win_probability", 51), "Model win chance 51%"),
        (reason("going", "Soft"), "Going Soft"),
        (reason("runner_or", None), "Official rating n/a"),
        (reason("dam_win_rate", 0.0, kind="lowest", scope="picks"), "Dam win rate 0% · lowest among picks"),
        (reason("trainer_runs", 1240), "Trainer runs 1,240"),
        (reason("model_rank", 1), "Model rank 1"),
        (reason("pedigree_score", 39.43, kind="rank", rank=3), "Pedigree score 39.4 · 3rd in field"),
        (reason("runner_sp_dec", 4.5), "Starting price (decimal) 4.5"),
    ],
)
def test_evidence_labels(r, expected):
    assert evidence(r) == expected


def test_evidence_formats_the_data_value_and_names_a_filter():
    r = reason("jockey_win_rate", 18.5, kind="highest")  # cited as a percentage
    assert evidence(r, data_value=0.185) == "Jockey win rate 18.5% · highest in field"
    assert evidence(reason("win_probability", "23"), data_value=23) == "Model win chance 23%"
    assert evidence(reason("jockey_win_rate", 0.3), data_value=0.3, qualifier="Turf") == "Jockey win rate 30% (Turf)"


def test_every_citable_field_has_a_label():
    assert set(FIELD_LABELS) >= CITABLE_FIELDS
