import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app import cardio, hevy_stats, personal, personal_apple, personal_workouts
from app.db import Database
from app.parser import Lift
from app.personal_training_audit import audit

START = datetime(2024, 5, 8, 23, 55, tzinfo=UTC)
TZ = timezone(timedelta(hours=10))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "training.sqlite")
    try:
        yield database
    finally:
        database.close()


def _report(db, strava=()):
    data = personal.summary(db, 1, TZ)
    data["strava"] = {"workouts": strava}
    data["workout_groups"] = personal_workouts.groups(data)
    before = deepcopy(data)
    changes = db._connection.total_changes
    report = audit(db, 1, TZ, data)
    assert db._connection.total_changes == changes and data == before
    assert all(set(r) == {"label", "count", "detail", "review"} for r in report)
    assert "private" not in json.dumps(report)
    return {r["label"]: r for r in report}


def _workout(key, delay=0, sport="Running"):
    return {
        "id": key * 32, "type": sport, "source": "private device", "durationMin": 30,
        "start": (START + timedelta(seconds=delay)).isoformat(),
        "end": (START + timedelta(minutes=30, seconds=delay)).isoformat(),
        "route": [{"t": START.isoformat(), "lat": 1.12345, "lon": 2}],
    }


def test_grouped_records_repeated_sets_and_phone_replays_are_not_duplicates(db):
    records = [_workout(k, sport="Traditional Strength Training") for k in ("a", "b")]
    personal_apple.import_phone(db, 1, {"schema": personal_apple.SCHEMA, "workouts": records})
    db.hevy_mark_workout(1, "private-id")
    db.hevy_record_shape(1, "private-id", None, "private title", START.isoformat(), None)
    db.hevy_record_import(1, "private-id", 2)
    lift = Lift("private exercise", 45, raw="hevy:private exercise", reps=8)
    db.add_lifts(0, 1, "private", [lift, lift], hevy_workout_id="private-id", logged_at=START)
    db.add_lifts(0, 2, "private", [lift], hevy_workout_id="private-id", logged_at=START)
    session = db.cardio_session_add(1, [cardio.Segment("private", 30)], "easy", logged_at=START)
    result = _report(db, [{"activity": "WeightTraining", "title": "private title",
                           "started_at": START.isoformat(), "duration_s": 1800, "cardio_session_id": session}])
    assert result["Training sessions"]["count"] == 1
    assert "1 additional phone" in result["Apple workouts"]["detail"]
    assert "1 repeated" in result["Lift sets"]["detail"]
    assert not any(r["review"] for r in result.values())


def test_hevy_phone_delay_combines_a_single_session_without_rewriting_the_records(db):
    db.meta_set(personal.OWNER, "1")
    db.hevy_link(1, 0, "test")
    db.hevy_mark_workout(1, "private-id")
    db.hevy_record_shape(1, "private-id", None, "private title", START.isoformat(), None)
    db.hevy_record_import(1, "private-id", 2)
    db.add_lifts(0, 1, "private", [Lift("press", 45), Lift("press", 40)],
                 hevy_workout_id="private-id", logged_at=START)
    phone = dict(_workout("a", 4, "Traditional Strength Training"), source="Hevy",
                 activeKcal=180, avgHr=108, maxHr=138)
    phone.pop("route")
    personal_apple.import_phone(db, 1, {"schema": personal_apple.SCHEMA, "workouts": [phone]})
    assert hevy_stats.record(db, 1, "private-id", {"duration_seconds": 1769})
    result = _report(db)
    assert result["Training sessions"]["count"] == 1
    assert "2 records" in result["Training sessions"]["detail"]
    assert result["Lift sets"]["count"] == 2
    assert not any(r["review"] for r in result.values())
    data = personal.summary(db, 1, TZ)
    assert data["hevy"]["workouts"][0]["duration_s"] == 1769
    assert data["apple"][0]["duration_s"] == 1800
    assert data["apple"][0]["max_heart_rate"] == 138
    assert hevy_stats.record(db, 1, "private-id", {"duration_seconds": 200})
    conflict = _report(db)["Training sessions"]
    assert conflict["count"] == 2 and len(conflict["review"]) == 1


def test_matching_manual_sets_are_only_review_hints(db):
    lift = Lift("private exercise", 20, reps=8)
    db.add_lifts(0, 1, "private", [lift, lift], logged_at=START)
    result = _report(db)
    assert result["Lift sets"]["count"] == 2
    assert "matching manual sets" in result["Lift sets"]["review"][0]


def test_separate_nearby_sessions_and_exact_shared_tracks_flagged_once_per_pair(db):
    page = {"schema": personal_apple.SCHEMA, "workouts": [_workout("a"), _workout("b", 30)]}
    personal_apple.import_phone(db, 1, page)
    personal_apple.import_phone(db, 2, page)
    result = _report(db, [{"activity": "Run", "started_at": START.isoformat(), "duration_s": 1800},
                          {"activity": "Swim", "started_at": START.isoformat(), "duration_s": 1800}])
    assert result["Training sessions"]["count"] == 3
    note, = result["Training sessions"]["review"]
    assert note.startswith("2024-05-09 09:55")
    assert result["GPS routes"]["count"] == 2
    assert len(result["GPS routes"]["review"]) == 1
    assert "1.12345" not in json.dumps(result)


def test_missing_links_inconsistent_set_counts_and_cardio_duplicates(db):
    db.hevy_mark_workout(1, "private-id")
    db.hevy_record_shape(1, "private-id", None, "private title", START.isoformat(), None)
    db.hevy_record_import(1, "private-id", 3)
    db.add_lifts(0, 1, "private", [Lift("private", 45)], hevy_workout_id="orphan", logged_at=START)
    for i in range(2):
        db.cardio_session_add(1, [cardio.Segment("Run", 30)], "easy",
                              logged_at=START + timedelta(seconds=i * 30))
    with db._conn() as conn:
        missing = conn.execute("""
            INSERT INTO cardio_sessions(user_id, difficulty, logged_at, strava_activity_id)
            VALUES (1, 'easy', ?, 123456)
        """, (START.isoformat(),)).lastrowid
    result = _report(db, [{"started_at": START.isoformat(), "cardio_session_id": missing}])
    assert len(result["Lift sets"]["review"]) == 2
    assert len(result["Strava activities"]["review"]) == 1
    assert len(result["Cardio sessions"]["review"]) == 1
    assert len(result["Training sessions"]["review"]) == 1
