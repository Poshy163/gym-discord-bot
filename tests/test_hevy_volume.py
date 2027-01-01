"""Volume parity for the Hevy feed and the owner's saved workout detail."""

import json

import pytest

from app.hevy_client import (
    feed_description,
    index_templates,
    summarize_workout,
)


def test_raw_and_saved_assisted_workouts_agree_without_exposing_measurements():
    template = {"id": "T", "title": "Pull Up", "type": "bodyweight_assisted", "is_custom": False}
    templates = index_templates([template])
    sets = [
        {"weight_kg": 40, "reps": 5, "type": "warmup"},
        {"weight_kg": 36, "reps": 6},
        {"weight_kg": 32, "reps": 6},
    ]
    raw = {"exercises": [{"title": "Pull Up", "exercise_template_id": "T", "sets": sets}]}
    saved = {"duration_s": 1200, "exercises": [
        {"title": "Pull Up", "kind": "bodyweight_assisted", "is_custom": False, "sets": sets},
    ]}
    for workout, catalogue in [(raw, templates), (saved, None)]:
        summary = summarize_workout(workout, catalogue, bodyweight_kg=80.5)
        exercise, = summary["exercises"]
        # (80.5 - 40) * 5 + (80.5 - 36) * 6 + (80.5 - 32) * 6
        assert summary["volume_kg"] == exercise["volume_kg"] == 760.5
        assert summary["volume_source"] == "sets"
        assert summary["total_reps"] == 17
        assert exercise["assisted"] is True
        assert summary["top"] is exercise["best_weight_kg"] is exercise["best_reps"] is None
        assert exercise["set_details"] == [[36, 6], [32, 6]]
        assert "80.5" not in json.dumps(summary)
        assert "bodyweight_kg" not in json.dumps(summary)
    assert summarize_workout(saved)["duration_seconds"] == 1200


@pytest.mark.parametrize("bodyweight", [None, 0, -1, True, "NaN", float("inf"), 6553.5, {}])
def test_no_usable_bodyweight_never_credits_assistance(bodyweight):
    workout = {"exercises": [
        {"title": "Pull Up (Assisted)", "sets": [{"weight_kg": 70, "reps": 5}]},
        {"title": "Chin Up (Weighted)", "sets": [{"weight_kg": 12.5, "reps": 4}]},
        {"title": "Bench Press", "sets": [{"weight_kg": 50, "reps": 5}]},
    ]}
    summary = summarize_workout(workout, bodyweight_kg=bodyweight)
    assert [ex["volume_kg"] for ex in summary["exercises"]] == [0, 50, 250]
    assert summary["volume_kg"] == 300
    assert summary["volume_source"] == "partial"
    assert summary["top"] == {"title": "Bench Press", "weight_kg": 50, "reps": 5}


@pytest.mark.parametrize(("title", "kind", "weight", "expected"), [
    ("Pull Up (Assisted)", None, 10, 900),
    ("Pull Up (Band)", None, 25, 750),
    ("Chin-Up (Assisted)", "bodyweight_assisted", 100, 0),
    ("Chest Dip (Assisted)", "bodyweight_assisted", 130, 0),
    ("Triceps Dip", "bodyweight_assisted", 0, 1000),
    ("Dip", "bodyweight_weighted", 20, 1200),
    ("Chin Up (Weighted)", "bodyweight_weighted", 5, 1050),
    ("Handstand Push Ups", "reps_only", None, 1000),
    ("Pull Up", "reps_only", None, 1000),
])
def test_documented_library_movements(title, kind, weight, expected):
    workout = {"exercises": [
        {"title": title, "kind": kind, "sets": [{"weight_kg": weight, "reps": 10}]},
    ]}
    summary = summarize_workout(workout, bodyweight_kg=100)
    assert summary["volume_kg"] == expected
    assert type(summary["volume_kg"]) is int


@pytest.mark.parametrize(("title", "kind", "custom", "expected"), [
    ("Pull Up (Assisted)", "bodyweight_assisted", True, 0),
    ("Pull Up (Weighted)", "bodyweight_weighted", True, 100),
    ("Chin Up", "reps_only", True, 0),
    ("Push Up (Assisted)", "bodyweight_assisted", False, 0),
    ("Push Up (Weighted)", "bodyweight_weighted", False, 100),
    ("Bench Dip", "bodyweight_weighted", False, 100),
    ("Dip", "weight_reps", False, 100),
])
def test_custom_partial_and_external_only_exercises(title, kind, custom, expected):
    sets = [{"weight_kg": None if kind == "reps_only" else 10, "reps": 10}]
    template = {"id": "T", "title": title, "type": kind, "is_custom": custom}
    raw = {"exercises": [{"title": title, "exercise_template_id": "T", "sets": sets}]}
    saved = {"exercises": [{"title": title, "kind": kind, "is_custom": custom, "sets": sets}]}
    for workout, catalogue in [(raw, index_templates([template])), (saved, None)]:
        summary = summarize_workout(workout, catalogue, bodyweight_kg=100)
        assert summary["volume_kg"] == expected
        if kind == "bodyweight_assisted":
            assert summary["top"] is None
            assert summary["exercises"][0]["assisted"]


def test_volume_rounds_after_summing_all_exercises_and_sets():
    workout = {"exercises": [
        {"title": "Pull Up (Assisted)", "sets": [{"weight_kg": 40, "reps": 1}] * 2},
        {"title": "Dip (Weighted)", "sets": [{"weight_kg": 10, "reps": 1}]},
    ]}
    summary = summarize_workout(workout, bodyweight_kg=80.02)
    assert [ex["volume_kg"] for ex in summary["exercises"]] == [80, 90]
    assert summary["volume_kg"] == 170.1


def test_invalid_sets_are_not_interpreted_as_unassisted_or_negative_loads():
    workout = {"exercises": [None, {"title": "Chest Dip (Assisted)", "sets": [
        None, {"reps": 5}, {"reps": 10, "weight_kg": -30},
        {"reps": 5, "weight_kg": float("nan")}, {"reps": -2, "weight_kg": 20},
        {"reps": float("inf"), "weight_kg": 25}, {"reps": 0.5, "weight_kg": 25},
        {"reps": True, "weight_kg": 40}, {"reps": 5, "weight_kg": 1e300},
    ]}]}
    summary = summarize_workout(workout, bodyweight_kg=80)
    assert summary["volume_kg"] == 0
    assert summary["top"] is None
    json.dumps(summary, allow_nan=False)


@pytest.mark.parametrize(("title", "kind", "custom", "source"), [
    ("Dips", "reps_only", False, "partial"),
    ("Chin Up (Weighted)", "bodyweight_weighted", False, "partial"),
    ("Unknown movement", "bodyweight_assisted", False, "partial"),
    ("Pull Up", "bodyweight_assisted", True, "sets"),
    ("Bench Press", "weight_reps", False, "sets"),
])
def test_unavailable_bodyweight_is_identified_without_reading_other_fields(title, kind, custom, source):
    workout = {
        "bodyweight_kg": 100, "weight_kg": 100, "measurements": [{"weight_kg": 100}],
        "exercises": [{"title": title, "kind": kind, "is_custom": custom,
                       "sets": [{"weight_kg": 15, "reps": 5}]}],
    }
    summary = summarize_workout(workout)
    assert summary["volume_source"] == source
    assert summary["volume_kg"] <= 75
    assert "100" not in json.dumps(summary)


@pytest.mark.parametrize(("declaration", "expected"), [
    ("Hevy volume: 1,234.5 kg", 1234.5),
    ("  HEVY VOLUME: 1234.5kg  ", 1234.5),
    ("Hevy volume: 999,999,999.9 kg", 999999999.9),
    ("Hevy volume: 15.0 KG", 15),
    ("Hevy volume: 0 kg", 0),
])
def test_a_single_declared_total_overrides_the_session_only(declaration, expected):
    description = f"Felt good.\r\n{declaration}\r\nNext session on Sunday."
    summary = summarize_workout({"description": description, "exercises": [
        {"title": "Pull Up (Assisted)", "sets": [{"weight_kg": 20, "reps": 10}]},
        {"title": "Bench Press", "sets": [{"weight_kg": 50, "reps": 5}]},
    ]})
    assert summary["volume_source"] == "note"
    assert summary["volume_kg"] == expected
    assert summary["has_lifts"] is bool(expected)
    assert [ex["volume_kg"] for ex in summary["exercises"]] == [0, 250]
    assert summary["description"] == description
    assert feed_description(description) == "Felt good.\r\nNext session on Sunday."
    assert feed_description(declaration) is None


@pytest.mark.parametrize("description", [
    None, "Just a note", "Hevy volume: 123", "Hevy volume: 123 lb",
    "Target Hevy volume: 123 kg", "Hevy volume: 123 kg today", "Hevy volume: 123.45 kg",
    "Hevy volume: -1 kg", "Hevy volume: 1000000000 kg", "Hevy volume: 1,000,000,000 kg",
    "Hevy volume: 1,23 kg", "Hevy volume: 1234,567 kg", "Hevy volume: 12,3456 kg",
    "Hevy volume: NaN kg", "Hevy volume: 1e3 kg", "Hevy volume:\n123 kg",
    "Hevy volume: 1 kg\nhevy volume: 1 kg", "Hevy volume: 2 kg\nHevy volume: 3 lb",
])
def test_ambiguous_or_invalid_volume_notes_are_not_interpreted_or_removed(description):
    summary = summarize_workout({"description": description, "exercises": [
        {"title": "Bench Press", "sets": [{"weight_kg": 50, "reps": 5}]},
    ]})
    assert summary["volume_source"] == "sets"
    assert summary["volume_kg"] == 250
    assert feed_description(description) == description
