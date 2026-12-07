"""The data-alignment diagnostic: clean synthetic races score clean, and
race ids shuffled across rows (the notebook bug) are detected."""

import pandas as pd

from scripts.check_data_alignment import TEST_RACES_CSV, alignment_report, format_report


def races(shuffle_ids=False):
    rows = []
    for race in range(4):
        for pos in range(1, 6):
            rows.append(
                {
                    "race_race_id": f"rac_{race}",
                    "race_date": "2026-04-01",
                    "race_course": f"Course {race}",
                    "race_dist_meters": 1600.0,
                    "race_class": "Class 4",
                    "race_going": "Good",
                    "runner_position": pos,
                    "winner": int(pos == 1),
                }
            )
    df = pd.DataFrame(rows)
    if shuffle_ids:
        df["race_race_id"] = df["race_race_id"].shift(2).fillna("rac_0")  # ids taken from other rows
    return df


def test_aligned_data_is_clean():
    report = alignment_report(races())
    assert report["race_ids_with_several_courses"] == 0
    assert report["by_race_id"]["clean_positions"] == 1.0 and report["by_race_id"]["one_winner"] == 1.0


def test_misaligned_ids_are_detected():
    report = alignment_report(races(shuffle_ids=True))
    assert report["race_ids_with_several_courses"] > 0
    assert report["by_race_id"]["clean_positions"] < report["by_race_attributes"]["clean_positions"] == 1.0


def test_report_runs_on_the_shipped_data():
    text = format_report(alignment_report(pd.read_csv(TEST_RACES_CSV, low_memory=False)))
    assert "by race id + date" in text and "by race attributes" in text
