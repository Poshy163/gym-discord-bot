"""Manual Apple export imports remain local, replay-safe and owner-bound."""

from dataclasses import asdict

import pytest

from app import apple_health
from app.db import Database
from app.personal_apple import import_workouts


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "journal.sqlite3")
    try:
        yield database
    finally:
        database.close()


def _run(**changes):
    return {
        "activity": "Outdoor Run",
        "started_at": "2024-08-03T08:15:00+09:30",
        "ended_at": "2024-08-03T09:15:00+09:30",
        "duration_s": 1740,
        **changes,
    }


def test_pauses_summary_only_and_owner_isolation(db, caplog):
    workout = _run(
        source_name="Apple Watch", active_kcal=341.7, distance_m="5100",
        avg_heart_rate=145, id="private-id", user_id=77,
        route="private-route", metadata={"token": "private-token"}, weight_kg=80,
        elevation_m=130, effort=5,
    )
    data = {"workouts": [workout], "user_id": 77}
    assert import_workouts(db, -1, data) == {"accepted": 1, "duplicates": 0, "rejected": 0}
    assert db.apple_health_count(77) == 0
    assert db.apple_health_get(-1) is None
    assert db.bodyweight_history(0, -1) == []
    row = dict(db.apple_health_recent(-1)[0])
    assert row["activity"] == "Outdoor Run"
    assert row["started_at"] == "2024-08-02T22:45:00+00:00"
    assert row["ended_at"] == "2024-08-02T23:45:00+00:00"
    assert row["duration_s"] == 1740
    assert row["source_name"] == "Apple Watch"
    assert row["distance_m"] == 5100
    assert row["active_kcal"] == 341.7
    assert row["avg_heart_rate"] == 145
    assert row["effort"] is row["elevation_m"] is None
    assert row["message_id"] is row["channel_id"] is None
    assert "private-" not in str(row) + caplog.text
    assert import_workouts(db, 77, data)["accepted"] == 1
    assert db.apple_health_count(77) == db.apple_health_count(-1) == 1


def test_replays_with_different_ids_offsets_and_labels(db):
    replay = _run(
        id="not-the-identifier", activity="Running", duration_s=1600,
        started_at="2024-08-02T22:45:00Z", ended_at="2024-08-02T23:45:00Z",
    )
    different_end = _run(ended_at="2024-08-03T09:15:01+09:30")
    response = import_workouts(db, 42, {"workouts": [_run(), replay, different_end]})
    assert response == {"accepted": 2, "duplicates": 1, "rejected": 0}
    assert import_workouts(db, 42, {"workouts": [replay]})["duplicates"] == 1
    assert all(r["activity"] == "Outdoor Run" for r in db.apple_health_recent(42))


def test_legacy_uuid_duplicate_preserves_shortcut_record_and_link(db):
    db.apple_health_link(42, apple_health.token_hash("legacy-token"))
    old = apple_health.parse_workout(_run(
        activity="Running", uuid="legacy-key", duration_s=3600,
        started_at="2024-08-02T22:45:00.998Z", ended_at="2024-08-02T23:45:00.853Z",
    ))
    db.apple_health_add_workout(42, **asdict(old))
    previous = dict(db.apple_health_recent(42)[0])
    link = dict(db.apple_health_get(42))
    response = import_workouts(db, 42, {"workouts": [
        _run(), _run(started_at="2024-08-03T08:15:01+09:30"),
    ]})
    assert response == {"accepted": 1, "duplicates": 1, "rejected": 0}
    assert dict(db.apple_health_recent(42)[-1]) == previous
    assert dict(db.apple_health_get(42)) == link


def test_invalid_records_never_prevent_valid_siblings(db):
    invalid = [
        None, [], {}, _run(activity={}), _run(activity=" "), _run(activity="x" * 101),
        _run(source_name=True), _run(activity="\ud800"), _run(source_name="\0"),
        _run(started_at="2024-08-02T22:45:00"), _run(ended_at="bad"),
        _run(ended_at="2024-08-02T22:40:00Z"), _run(ended_at="2024-08-15T09:15:00Z"),
        _run(duration_s=None), _run(duration_s=3601), _run(duration_s=False),
        _run(duration_s=0), _run(duration_s=float("nan")), _run(distance_m=-5),
        _run(distance_m=True), _run(avg_heart_rate=301), _run(active_kcal="inf"),
        _run(active_kcal=10**500), _run(source_name=["private"]),
    ]
    result = import_workouts(db, 42, {"workouts": [*invalid, _run(), _run()]})
    assert result == {"accepted": 1, "duplicates": 1, "rejected": len(invalid)}
    assert db.apple_health_count(42) == 1
    assert import_workouts(db, 42, {"workouts": [None]}) == {
        "accepted": 0, "duplicates": 0, "rejected": 1,
    }


@pytest.mark.parametrize("data", [
    None, [], {}, {"workouts": "invalid"}, {"workouts": []}, {"workouts": [_run()] * 101},
])
def test_reject_bad_batches_before_writing(db, data):
    with pytest.raises(ValueError, match="100"):
        import_workouts(db, 42, data)
    assert not db.apple_health_count(42)


def test_full_sized_batch_counts_each_repeat(db):
    result = import_workouts(db, 42, {"workouts": [_run()] * 100})
    assert result == {"accepted": 1, "duplicates": 99, "rejected": 0}
