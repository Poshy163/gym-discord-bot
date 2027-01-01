"""Local training and nutrition work with no member mirror or worker."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.cardio import Segment
from app.db import Database
from app.parser import Lift
from app.personal_fitness import mutate, summary

OWNER = 123456789012345678
OTHER = 234567890123456789
TZ = timezone(timedelta(hours=10, minutes=30))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "profile.db")
    yield database
    database.close()


def act(db, action, **data):
    mutate(db, OWNER, TZ, {"action": action, **data})


def view(db):
    return summary(db, OWNER, TZ)


def test_personal_lift_history_and_goals(db):
    db.add_lifts(71, OWNER, "Previous name", [Lift("bench press", 75)])
    act(db, "goal", equipment="bench", target_kg=100)
    act(db, "lift", equipment="Bench", weight_kg="90.5", reps="5",
        logged_at="2021-01-01T00:20", user_id=OTHER, guild=71)
    result = view(db)
    assert result["stats"]["lifts"] == 2
    assert result["stats"]["exercises"] == 1
    assert result["goals"][0]["current_best"] == 90.5
    assert result["bests"][0]["set_on"] == "2020-12-31T13:50:00+00:00"
    entry = next(r for r in result["lifts"] if r["weight_kg"] == 90.5)
    assert entry["reps"] == 5
    assert not entry["hevy"]
    act(db, "lift", id=entry["id"], equipment="bench", weight_kg=70, reps=None)
    assert view(db)["goals"][0]["current_best"] == 75
    assert view(db)["bests"][0]["best"] == 75
    act(db, "lift_delete", id=entry["id"])
    act(db, "goal_delete", equipment="Bench")
    assert view(db)["goals"] == []
    assert view(db)["stats"]["lifts"] == 1
    assert not summary(db, OTHER, TZ)["lifts"]


def test_bodyweight_relative_goals_exclude_absolute_load(db):
    act(db, "lift", equipment="Dips", weight_kg=75)
    act(db, "lift", equipment="Dips", weight_kg=0, bw=True)
    act(db, "lift", equipment="Dips", weight_kg=10, bw=True)
    act(db, "goal", equipment="Dips", target_kg=20, bw=True)
    assert view(db)["goals"][0]["current_best"] == 10


def test_old_assisted_rows_keep_history_and_cannot_set_weight_records(tmp_path):
    from app import hevy_stats

    path = tmp_path / "old.db"
    old = Database(path)
    try:
        old.meta_set("personal_owner_v1", str(OWNER))
        old.hevy_link(OWNER, 1, "enc")
        for wid, name, kg in (("a", "Pull Up (Assisted)", 45), ("b", "Pull Up (Weighted)", 12)):
            lift = Lift("pull ups", kg, raw="hevy:" + name, reps=5, bodyweight_add=wid == "b")
            assert old.hevy_import_lifts(OWNER, wid, 1, "owner", [lift], None)
            assert hevy_stats.record(old, OWNER, wid, {"volume_kg": kg * 5, "set_count": 1})
        with old._conn() as conn:
            conn.execute("ALTER TABLE lifts DROP COLUMN hevy_assisted")
            conn.execute("ALTER TABLE hevy_workout_stats DROP COLUMN volume_partial")
    finally:
        old.close()
    for _ in range(2):
        current = Database(path)
        try:
            data = view(current)
            assert [(r["weight_kg"], r["assisted"]) for r in data["lifts"]] == [(12, 0), (45, 1)]
            assert [r["best"] for r in data["bests"]] == [12]
            assert current.bests_for_equipment(OWNER, ["pull ups"], hevy_only=True) == {"pull ups": 12}
            with current._read_snapshot() as conn:
                assert hevy_stats.read(conn, OWNER, "a")["volume_kg"] is None
                assert hevy_stats.read(conn, OWNER, "b")["volume_kg"] == 60
        finally:
            current.close()


def test_imported_hevy_rows_are_visible_but_protected(db):
    db.add_lifts(42, OWNER, "Old name", [Lift("squat", 75)],
                 hevy_workout_id="workout-key")
    db.add_lifts(43, OWNER, "Old name", [Lift("bench press", 70, raw="hevy:Bench")])
    result = view(db)
    assert len(result["lifts"]) == 2
    assert "workout-key" not in json.dumps(result)
    for row in result["lifts"]:
        assert row["hevy"]
        with pytest.raises(ValueError):
            act(db, "lift_delete", id=row["id"])
        with pytest.raises(ValueError):
            act(db, "lift", id=row["id"], equipment="Bench", weight_kg=99)
    assert view(db)["lifts"] == result["lifts"]


def test_meals_pair_and_split_without_touching_other_rows(db):
    act(db, "meal", kcal="320", protein_g=20, note="Lunch")
    act(db, "meal", kcal=100, note="Snack")
    act(db, "meal", protein_g=15)
    result = view(db)
    assert result["today"]["kcal"] == 420
    assert result["today"]["protein_g"] == 35
    assert len(result["meals"]) == 3
    entry = next(m for m in result["meals"] if m["note"] == "Lunch")
    assert entry["id"].startswith("c")
    act(db, "meal", id=entry["id"], kcal="", protein_g=16, note="Lunch")
    updated = next(m for m in view(db)["meals"] if m["note"] == "Lunch")
    assert updated["id"].startswith("p")
    assert updated["logged_at"] == entry["logged_at"]
    assert view(db)["today"]["protein_g"] == 31
    act(db, "meal", id=updated["id"], kcal=120, protein_g=12, note="Lunch")
    assert view(db)["today"]["kcal"] == 220
    updated = next(m for m in view(db)["meals"] if m["note"] == "Lunch")
    act(db, "meal_delete", id=updated["id"])
    assert view(db)["today"]["kcal"] == 100
    assert view(db)["today"]["protein_g"] == 15
    assert len(view(db)["meals"]) == 2


def test_meal_transaction_rolls_back_on_partial_failure(db):
    with db._conn() as conn:
        conn.execute("""CREATE TRIGGER stop_protein BEFORE INSERT ON protein_entries
                        BEGIN SELECT RAISE(ABORT, 'forced failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        act(db, "meal", kcal=120, protein_g=12)
    assert view(db)["meals"] == []


def test_meal_history_pairs_only_matching_owner_and_source(db):
    stamp = datetime.now(TZ)
    db.calorie_add(70, OWNER, "Old", 120, message_id=9, logged_at=stamp)
    db.protein_add(70, OTHER, "Other", 15, message_id=9, logged_at=stamp)
    db.calorie_add(70, OWNER, "Old", 170, message_id=10, logged_at=stamp)
    db.protein_add(70, OWNER, "Old", 8, message_id=10, logged_at=stamp)
    db.calorie_add(70, OWNER, "Old", 160, logged_at=stamp)
    db.protein_add(70, OWNER, "Old", 6, logged_at=stamp)
    meals = view(db)["meals"]
    assert len(meals) == 4
    assert next(m for m in meals if m["kcal"] == 170)["protein_g"] == 8
    assert next(m for m in meals if m["kcal"] == 120)["protein_g"] is None
    assert next(m for m in meals if m["kcal"] == 160)["protein_g"] is None
    assert view(db)["today"]["protein_g"] == 14
    for row in meals:
        act(db, "meal_delete", id=row["id"])
    assert summary(db, OTHER, TZ)["today"]["protein_g"] == 15


def test_nutrition_targets_saved_foods_and_local_dates(db):
    today = datetime.now(TZ).date()
    act(db, "targets", kcal="2100", protein_g=100, weekend_kcal=2300)
    act(db, "meal", kcal=100, logged_at=f"{today}T00:00")
    act(db, "meal", kcal=500, logged_at=f"{today - timedelta(days=1)}T23:59")
    result = view(db)
    assert result["targets"] == {
        "kcal": 2100, "protein_g": 100, "weekend_kcal": 2300, "weekend_protein_g": None,
    }
    assert result["today"]["target_kcal"] == (2300 if today.weekday() >= 5 else 2100)
    assert result["today"]["kcal"] == 100
    act(db, "food", display="Egg  roll", kcal=210, protein_g=10)
    act(db, "food", display="Egg roll", kcal=220, protein_g=11)
    assert view(db)["foods"] == [
        {"name": "egg roll", "display": "Egg roll", "kcal": 220, "protein_g": 11},
    ]
    act(db, "food_delete", name="egg roll")
    assert not view(db)["foods"]


def test_link_protein_to_owner_weight_and_switch_back_to_fixed(db):
    act(db, "targets", kcal=2100, protein_g=100, weekend_protein_g=90)
    db.set_bodyweight(42, OTHER, 90)
    with pytest.raises(ValueError, match="weigh-in"):
        act(db, "targets", kcal=2200, grams_per_kg=1.5)
    assert view(db)["targets"]["kcal"] == 2100
    db.set_bodyweight(0, OWNER, 80)
    act(db, "targets", kcal=2200, grams_per_kg="1.5")
    assert view(db)["today"]["target_protein_g"] == 120
    assert view(db)["grams_per_kg"] == 1.5
    assert view(db)["targets"]["weekend_protein_g"] is None
    db.set_bodyweight(0, OWNER, 82)
    assert view(db)["today"]["target_protein_g"] == 123
    with pytest.raises(ValueError, match="ratio"):
        act(db, "targets", kcal=2300, grams_per_kg=10)
    assert view(db)["grams_per_kg"] == 1.5
    assert view(db)["targets"]["kcal"] == 2200
    act(db, "targets", protein_g=110, grams_per_kg="")
    db.set_bodyweight(0, OWNER, 79)
    assert view(db)["today"]["target_protein_g"] == 110
    assert view(db)["grams_per_kg"] is None


def test_saved_meals_recalculate_and_flag_missing_ingredients(db):
    db.calorie_food_set(47, OTHER, "bread", "Bread", 110, 5)
    act(db, "food", display="Egg", kcal=80, protein_g=7)
    with pytest.raises(ValueError, match="bread"):
        act(db, "recipe", display="Breakfast", text="2x egg, 0.5 bread")
    act(db, "food", display="Bread", kcal=100, protein_g=4)
    act(db, "recipe", display="Breakfast", text="2x egg, 0.5 bread")
    recipe = view(db)["recipes"][0]
    assert recipe["kcal"] == 210
    assert recipe["protein_g"] == 16
    assert not summary(db, OTHER, TZ)["recipes"]
    act(db, "food", display="Bread", kcal=120, protein_g=4)
    assert view(db)["recipes"][0]["kcal"] == 220
    act(db, "food_delete", name="egg")
    recipe = view(db)["recipes"][0]
    assert recipe["missing"] == ["egg"]
    assert recipe["kcal"] is None
    act(db, "recipe_delete", name="Breakfast")
    assert not view(db)["recipes"]


def test_cardio_history_edit_and_delete(db):
    act(db, "cardio", activity="Walk", minutes="35", difficulty="easy")
    session = view(db)["cardio"][0]
    assert session["activity"] == "Walk"
    act(db, "cardio", id=session["id"], activity="Bike", minutes=30, difficulty="hard")
    result = view(db)
    assert result["cardio"][0]["activity"] == "Bike"
    assert result["cardio"][0]["difficulty"] == "hard"
    assert result["stats"]["cardio_minutes"] == 30
    assert result["stats"]["cardio_sessions"] == 1
    act(db, "cardio_delete", id=session["id"])
    assert not view(db)["cardio"]


def test_program_progression_and_history_are_separate(db):
    act(db, "program", name="Mix", pace="aggressive", text="20m bike level 4, 15m rower")
    program = view(db)["programs"][0]
    act(db, "cardio", program_id=program["id"], difficulty="easy")
    result = view(db)
    session = result["cardio"][0]
    assert session["multi"]
    assert session["activity"] == "bike + rower"
    assert session["minutes"] == 35
    assert session["segments"][0]["level"] == 4
    assert result["programs"][0]["segments"][0]["level"] == 5
    with pytest.raises(ValueError):
        act(db, "cardio", id=session["id"], activity="Bike", minutes=60, difficulty="hard")
    act(db, "program_delete", name="Mix")
    assert view(db)["cardio"][0] == session
    assert not view(db)["programs"]


def test_other_profiles_are_private_and_cannot_be_edited(db):
    db.add_lifts(7, OTHER, "Other", [Lift("bench press", 50)])
    db.goal_set(7, OTHER, "bench press", 70, False)
    db.calorie_food_set(7, OTHER, "eggs", "Eggs", 100, 10)
    db.calorie_add(7, OTHER, "Other", 250)
    db.protein_add(7, OTHER, "Other", 18)
    db.cardio_session_add(OTHER, [Segment("Row", 20)], "easy")
    db.cardio_program_set(OTHER, "Other", "Bike", "standard", [Segment("Bike", 30)])
    before = summary(db, OTHER, TZ)
    mine = view(db)
    assert all(not mine[key] for key in ("lifts", "goals", "meals", "foods", "cardio", "programs"))
    for data in [
        {"action": "lift", "id": 1, "equipment": "Squat", "weight_kg": 80},
        {"action": "lift_delete", "id": 1},
        {"action": "goal_delete", "equipment": "Bench"},
        {"action": "food_delete", "name": "eggs"},
        {"action": "meal", "id": "c1", "kcal": 350},
        {"action": "meal_delete", "id": "p1"},
        {"action": "cardio", "id": 1, "activity": "Walk", "minutes": 20},
        {"action": "cardio_delete", "id": 1},
        {"action": "cardio", "program_id": 1},
        {"action": "program_delete", "name": "Bike"},
    ]:
        with pytest.raises(ValueError):
            mutate(db, OWNER, TZ, {**data, "user_id": OTHER, "guild_id": 7})
    assert summary(db, OTHER, TZ) == before


@pytest.mark.parametrize("data", [
    {"action": "lift", "weight_kg": 0, "equipment": "Bench"},
    {"action": "lift", "weight_kg": 50, "equipment": "Bench", "reps": 1.1},
    {"action": "lift", "weight_kg": 50, "equipment": "!!!"},
    {"action": "meal", "kcal": "NaN"},
    {"action": "meal", "kcal": True},
    {"action": "meal", "kcal": 500, "protein_g": -50},
    {"action": "meal", "kcal": 500, "logged_at": "2025-02-30"},
    {"action": "meal", "kcal": 0},
    {"action": "food", "display": "Rice", "kcal": "inf"},
    {"action": "targets", "weekend_kcal": 2300},
    {"action": "targets", "protein_g": 550},
    {"action": "cardio", "activity": "Bike", "minutes": 0},
    {"action": "cardio", "activity": "Bike", "minutes": 20, "difficulty": ["easy"]},
    {"action": "cardio_delete", "id": 2**63},
    {"action": "unknown"},
])
def test_invalid_data_is_rejected_without_writes(db, data):
    before = view(db)
    with pytest.raises(ValueError):
        mutate(db, OWNER, TZ, data)
    assert view(db) == before
