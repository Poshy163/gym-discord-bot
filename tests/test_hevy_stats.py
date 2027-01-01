"""Only numeric totals from visible Hevy workouts belong in the local cache."""

from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from app import hevy_client, hevy_stats, personal
from app.db import Database

OWNER, MEMBER = 42, 84
WHEN = datetime(2026, 4, 1, tzinfo=UTC)


@pytest.fixture
def db():
    with closing(Database(":memory:")) as journal:
        journal.meta_set(personal.OWNER, str(OWNER))
        for uid in (OWNER, MEMBER):
            journal.hevy_link(uid, 9, "not-a-real-key")
            journal.hevy_mark_workout(uid, "w")
        yield journal


def _read(db, uid=OWNER, wid="w"):
    with db._read_snapshot() as conn:
        return hevy_stats.read(conn, uid, wid)


def _count(db):
    with db._read_snapshot() as conn:
        return conn.execute("SELECT count(*) FROM hevy_workout_stats").fetchone()[0]


def test_cache_only_stores_totals_and_replaces_them_without_touching_imports(db):
    summary = hevy_client.summarize_workout({
        "id": "w", "title": "Private", "description": "Personal notes",
        "start_time": WHEN.isoformat(), "end_time": (WHEN + timedelta(minutes=30)).isoformat(),
        "exercises": [
            {"title": "A", "notes": "Private", "sets": [
                {"type": "warmup", "weight_kg": 10, "reps": 10, "rpe": 6},
                {"type": "normal", "weight_kg": 30, "reps": 8, "rpe": 8.5},
            ]},
            {"title": "B", "sets": [{"distance_meters": 500, "duration_seconds": 120}]},
        ],
    })
    summary.update(media=["private"], bodyweight=99)
    before = dict(db.hevy_get_import(OWNER, "w"))
    assert hevy_stats.record(db, OWNER, "w", summary)
    stored = _read(db)
    assert stored == {
        "set_count": 3, "total_reps": 18, "exercise_count": 2, "volume_kg": 340,
        "best_rpe": 8.5, "duration_seconds": 1800, "distance_m": 500, "warmup_set_count": 1,
    }
    with db._read_snapshot() as conn:
        assert set(conn.execute("SELECT * FROM hevy_workout_stats").fetchone().keys()) == {
            "user_id", "workout_id", "volume_partial", *stored,
        }
    writes = db._connection.total_changes
    assert not hevy_stats.record(db, OWNER, "w", summary)
    assert db._connection.total_changes == writes
    assert hevy_stats.record(db, OWNER, "w", dict(summary, total_reps=19, best_rpe=None))
    assert _read(db)["total_reps"] == 19 and _read(db)["best_rpe"] is None
    assert _count(db) == 1 and dict(db.hevy_get_import(OWNER, "w")) == before


def test_other_member_needs_exact_successful_workout_post_and_no_later_edits(db):
    summary = {"set_count": 2}
    db.hevy_mark_workout(MEMBER, "other")
    for uid, kind, status, wid in ((OWNER, "workout", "sent", "w"), (MEMBER, "workout", "sent", "other"),
                                   (MEMBER, "workout", "failed", "w"), (MEMBER, "backfill", "sent", "w"),
                                   (MEMBER, "correction", "sent", "w")):
        db.hevy_record_post(uid, kind=kind, status=status, workout_id=wid, at=WHEN)
    assert not hevy_stats.record(db, MEMBER, "w", summary)
    assert _count(db) == 0
    db.hevy_record_post(MEMBER, kind="workout", status="sent", workout_id="w", at=WHEN)
    assert hevy_stats.record(db, MEMBER, "w", summary)
    assert _read(db, MEMBER)["set_count"] == 2 and _read(db) is None
    db.hevy_record_shape(MEMBER, "w", None, "Private edit", None, (WHEN + timedelta(seconds=1)).isoformat())
    assert not hevy_stats.record(db, MEMBER, "w", {"set_count": 5})
    assert _read(db, MEMBER) is None


def test_shared_subtotals_keep_their_qualification_without_saving_measurements(db):
    db.hevy_record_post(MEMBER, kind="workout", status="sent", workout_id="w", at=WHEN)
    summary = {"set_count": 2, "volume_kg": 30.5, "volume_source": "partial"}
    assert hevy_stats.record(db, MEMBER, "w", summary)
    assert _read(db, MEMBER)["volume_source"] == "partial"
    assert _read(db, MEMBER)["volume_kg"] == 30.5
    assert hevy_stats.record(db, MEMBER, "w", dict(summary, volume_source="note"))
    assert "volume_source" not in _read(db, MEMBER)


def test_only_matching_active_imports_and_cascade_on_unlink(db):
    assert not hevy_stats.record(db, OWNER, "absent", {"set_count": 1})
    assert not hevy_stats.record(db, OWNER, "w", {"id": "another", "set_count": 1})
    assert _count(db) == 0
    assert hevy_stats.record(db, OWNER, "w", {"set_count": 0})
    db.hevy_retract_workout(OWNER, "w")
    assert not hevy_stats.record(db, OWNER, "w", {"set_count": 1})
    assert _read(db) is None
    db.hevy_unlink(OWNER)
    assert _count(db) == 0
    db.hevy_mark_workout(OWNER, "orphan")
    assert not hevy_stats.record(db, OWNER, "orphan", {"set_count": 1})


def test_invalid_values_cannot_add_text_or_break_sync(db):
    for bad in (None, [], {}, {"notes": "Private"}, {"set_count": False}):
        assert not hevy_stats.record(db, OWNER, "w", bad)
    assert _count(db) == 0
    assert hevy_stats.record(db, OWNER, "w", {
        "set_count": 0, "volume_kg": float("nan"), "best_rpe": 11, "distance_m": -1,
        "exercise_count": [], "duration_seconds": 10**500, "total_reps": 0.5,
        "warmup_set_count": "Private",
    })
    assert {k: v for k, v in _read(db).items() if v is not None} == {"set_count": 0}


def test_missing_cache_or_failed_writer_cannot_interrupt_worker(db):
    with db._conn() as conn:
        conn.execute("DROP TABLE hevy_workout_stats")
    assert not hevy_stats.record(db, OWNER, "w", {"set_count": 1})
    assert _read(db) is None
    assert not hevy_stats.record(object(), OWNER, "w", {"set_count": 1})
    assert db.hevy_get_import(OWNER, "w") is not None


def test_cache_bound_uses_import_order_per_user(db, monkeypatch):
    monkeypatch.setattr(hevy_stats, "_LIMIT", 2)
    db.hevy_record_post(MEMBER, kind="workout", status="sent", workout_id="w", at=WHEN)
    assert hevy_stats.record(db, MEMBER, "w", {"set_count": 1})
    for wid in ("w", "second", "third"):
        db.hevy_mark_workout(OWNER, wid)
        assert hevy_stats.record(db, OWNER, wid, {"set_count": 3})
    assert _count(db) == 3
    assert _read(db, MEMBER)["set_count"] == 1
    assert _read(db, OWNER, "w") is None and db.hevy_get_import(OWNER, "w")
    assert all(_read(db, OWNER, wid)["set_count"] == 3 for wid in ("second", "third"))
