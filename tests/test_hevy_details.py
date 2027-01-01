"""Offline checks for the private exercise log, including historical imports."""

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from app import hevy_client, hevy_details, hevy_stats
from app.db import Database

START = "2026-02-01T08:30:00Z"
VERSION = "2026-02-01T09:00:00Z"
TEMPLATES = {"001": {"type": "bodyweight_assisted"}, "002": {"type": "bodyweight_weighted"}}


def _workout(wid="one"):
    return {
        "id": wid, "start_time": START, "end_time": VERSION, "updated_at": VERSION,
        "title": "Session", "description": "Focus on reps", "api_key": "do-not-store",
        "exercises": [
            {"title": "Pull Up", "exercise_template_id": "001", "notes": "Controlled",
             "supersets_id": 0, "rest_seconds": 40, "extra": "do-not-store",
             "sets": [{"weight_kg": 12.5, "reps": 9, "type": "warmup"},
                      {"weight_kg": 10, "reps": 7, "rpe": 8.5, "type": "failure"},
                      {"weight_kg": 10, "reps": 7, "rpe": 8.5, "type": "failure"}]},
            {"title": "Dip", "exercise_template_id": "002", "superset_id": 0,
             "sets": [{"type": "dropset", "weight_kg": "2.5", "reps": 6},
                      {"weight_kg": 0, "reps": 12, "ignored": "do-not-store"}]},
            {"title": "Stairs", "sets": [{"custom_metric": 12, "duration_seconds": 60,
                                           "distance_meters": 40.5}]},
            {"title": "Dip", "sets": [{"reps": 4}]},
        ],
    }


@pytest.fixture
def db(tmp_path):
    journal = Database(tmp_path / "journal.sqlite")
    journal.meta_set("personal_owner_v1", "7")
    journal.hevy_link(7, 42, "enc")
    journal.hevy_link(8, 42, "enc2")
    try:
        yield journal
    finally:
        journal.close()


@pytest.fixture
def worker(db, monkeypatch):
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setenv("DISCORD_TOKEN", "test-token-not-used")
    from app import bot

    loop = SimpleNamespace(run_in_executor=AsyncMock(side_effect=lambda _, fn: fn()))
    monkeypatch.setattr(bot, "bot", SimpleNamespace(loop=loop))
    monkeypatch.setattr(bot, "db", db)
    monkeypatch.setattr(bot, "HEVY_EDIT_SYNC", True)
    monkeypatch.setattr(hevy_client, "fetch_workout", Mock(side_effect=AssertionError("network")))
    return bot


def _seed(db, wid="one", uid=7):
    db.hevy_mark_workout(uid, wid)
    db.hevy_record_shape(uid, wid, None, "Session", START, VERSION)


def _read(db, wid="one", uid=7):
    with db._read_snapshot() as conn:
        return hevy_details.read(conn, uid, wid)


def _record(db, workout, uid=7):
    summary = hevy_client.summarize_workout(workout)
    return hevy_details.record(db, uid, workout["id"], workout, summary, TEMPLATES)


def test_owner_import_keeps_order_and_all_types_without_persisting_raw_data(db, worker):
    workout = _workout()
    original = deepcopy(workout)
    for uid in (7, 8):
        assert worker._hevy_import_workout(uid, 42, "A", workout, TEMPLATES)
    assert original == workout
    detail = _read(db)
    assert detail["duration_s"] == 1800 and detail["description"] == "Focus on reps"
    a, b, c, d = detail["exercises"]
    assert [ex["title"] for ex in (a, b, c, d)] == ["Pull Up", "Dip", "Stairs", "Dip"]
    assert a["kind"] == "bodyweight_assisted" and b["kind"] == "bodyweight_weighted"
    assert a["superset_id"] == b["superset_id"] == 0
    assert a["notes"] == "Controlled" and a["rest_seconds"] == 40
    assert [s["type"] for s in a["sets"]] == ["warmup", "failure", "failure"]
    assert a["sets"][1] == a["sets"][2] and a["sets"][1]["rpe"] == 8.5
    assert b["sets"][0]["weight_kg"] == 2.5 and b["sets"][0]["type"] == "dropset"
    assert b["sets"][1]["weight_kg"] == 0
    assert c["sets"] == [{"type": "normal", "weight_kg": None, "reps": None, "rpe": None,
                          "duration_seconds": 60, "distance_meters": 40.5, "custom_metric": 12}]
    assert d["sets"][0]["weight_kg"] is None and d["sets"][0]["reps"] == 4
    assert _read(db, uid=8) is None and hevy_details.pending(db, 8, 3) == []
    with db._read_snapshot() as conn:
        stored, = conn.execute("SELECT * FROM hevy_workout_details")
        assert stored["user_id"] == 7 and stored["duration_s"] == 1800 and stored["set_count"] == 7
        assert "do-not-store" not in stored["payload"] and "exercise_template_id" not in stored["payload"]
    # A template outage cannot strip load types on a repeat poll.
    assert worker._hevy_import_workout(7, 42, "A", workout, {}) is None
    assert worker._hevy_import_workout(7, 42, "A", dict(workout, exercises=[]), TEMPLATES) is None
    assert _read(db) == detail
    db.meta_set("personal_owner_v1", "8")
    assert _read(db) is None


def test_invalid_values_are_omitted_and_partial_snapshots_rejected(db):
    workout = _workout()
    assert not _record(db, workout)
    _seed(db)
    _seed(db, uid=9)
    assert not _record(db, workout, uid=9)
    workout["description"] = "a" * 9000
    workout["exercises"][0]["sets"][0] = {
        "rpe": 11, "weight_kg": float("inf"), "reps": -2, "distance_meters": float("nan"),
        "duration_seconds": True, "custom_metric": 10**30,
    }
    assert _record(db, workout)
    data = _read(db)
    json.dumps(data, allow_nan=False)
    assert len(data["description"]) == 8192
    assert all(v is None for k, v in data["exercises"][0]["sets"][0].items() if k != "type")
    del workout["exercises"][1]["sets"]
    assert not _record(db, workout)
    assert _read(db) == data


def test_events_refresh_or_discard_saved_details_and_ignore_a_stale_list(db, worker):
    old, newer = _workout(), _workout()
    worker._hevy_import_workout(7, 42, "A", old, TEMPLATES)
    newer["updated_at"] = "2026-02-02T09:00:00Z"
    newer["exercises"][0]["sets"][0]["reps"] = 10
    event = {"kind": "updated", "workout_id": "one", "workout": newer, "at": newer["updated_at"]}
    result, _ = asyncio.run(worker._hevy_apply_event(db.hevy_get(7), event, TEMPLATES, "A"))
    assert result == "replaced"
    assert not _record(db, old)
    assert _read(db)["exercises"][0]["sets"][0]["reps"] == 10
    event["kind"] = "deleted"
    asyncio.run(worker._hevy_apply_event(db.hevy_get(7), event, TEMPLATES, "A"))
    assert _read(db) is None and not _record(db, newer)
    assert not db._connection.execute("SELECT 1 FROM hevy_workout_details").fetchone()


def test_owner_history_outlives_stats_rollover_and_unlink_cascades(db, monkeypatch):
    monkeypatch.setattr(hevy_stats, "_LIMIT", 1)
    for wid in ("old", "new"):
        _seed(db, wid)
        assert _record(db, _workout(wid))
        assert hevy_stats.record(db, 7, wid, {"set_count": 7})
    assert db._connection.execute("SELECT count(*) FROM hevy_workout_stats").fetchone()[0] == 1
    assert _read(db, "old") and _read(db, "new")
    db.hevy_record_shape(7, "old", None, "Edited", START, "edited")
    assert _read(db, "old") is None
    db.hevy_unlink(7)
    assert not db._connection.execute("SELECT 1 FROM hevy_workout_details").fetchone()


def test_backfill_is_bounded_and_skips_stale_missing_or_already_loaded_imports(db, worker, monkeypatch):
    for i in range(7):
        _seed(db, str(i))
    fetch = Mock(side_effect=lambda _, wid: None if wid == "6" else _workout(wid))
    monkeypatch.setattr(hevy_client, "fetch_workout", fetch)

    def run():
        asyncio.run(worker._hevy_backfill_details(db.hevy_get(7), "key", TEMPLATES))

    run()
    assert fetch.call_args_list == [call("key", wid) for wid in ("6", "5", "4")]
    assert _read(db, "5") and _read(db, "4")
    assert _read(db, "6") is None and db.hevy_get_import(7, "6")["retracted_at"] is None
    fetch.side_effect = hevy_client.HevyError("unavailable")
    run()
    assert fetch.call_count == 4 and fetch.call_args == call("key", "3")
    fetch.side_effect = lambda _, wid: _workout(wid)
    run()
    run()
    assert fetch.call_count == 7 and hevy_details.pending(db, 7, 3) == []
    assert db.hevy_imported_count(7) == 7
    assert not db._connection.execute("SELECT 1 FROM lifts").fetchone()
    assert not db._connection.execute("SELECT 1 FROM hevy_feed_post").fetchone()


def test_backfill_ignores_an_account_change_in_flight(db, worker, monkeypatch):
    _seed(db)

    def fetch(_, wid):
        db.hevy_link(7, 42, "new")
        return _workout(wid)

    monkeypatch.setattr(hevy_client, "fetch_workout", fetch)
    asyncio.run(worker._hevy_backfill_details(db.hevy_get(7), "key", TEMPLATES))
    assert _read(db) is None


def test_unshaped_history_captures_details_from_the_existing_fetch(db, worker, monkeypatch):
    db.hevy_mark_workout(7, "one")
    fetch = Mock(return_value=_workout())
    monkeypatch.setattr(hevy_client, "fetch_workout", fetch)
    assert asyncio.run(worker._hevy_backfill_shapes(db.hevy_get(7), "key", TEMPLATES)) == 1
    assert _read(db)["exercises"][0]["kind"] == "bodyweight_assisted"
    asyncio.run(worker._hevy_backfill_details(db.hevy_get(7), "key", TEMPLATES))
    fetch.assert_called_once_with("key", "one")


def test_first_normal_poll_after_upgrade_gets_the_older_workout_once(db, worker, monkeypatch):
    db.hevy_mark_synced(7)
    db.hevy_mark_backfilled(7)
    db.hevy_mark_deep_done(7)
    db.hevy_set_profile(7, "A", "https://example.com/user/a")
    for i in range(11):
        _seed(db, str(i))
    monkeypatch.setattr(worker, "HEVY_FEED_CHANNEL_ID", None)
    monkeypatch.setattr(worker, "_hevy_templates", AsyncMock(return_value=TEMPLATES))
    monkeypatch.setattr(worker, "_integration_display_name", AsyncMock(return_value="A"))
    monkeypatch.setattr(hevy_client, "decrypt_key", lambda _: "test")
    monkeypatch.setattr(hevy_client, "fetch_workouts", Mock(return_value=[_workout(str(i)) for i in range(10)]))
    monkeypatch.setattr(hevy_client, "walk_workout_events", Mock(return_value=([], False)))
    fetch = Mock(return_value=_workout("10"))
    monkeypatch.setattr(hevy_client, "fetch_workout", fetch)
    for _ in range(2):
        result = asyncio.run(worker._hevy_sync_account(db.hevy_get(7)))
        assert result["new"] == result["lifts"] == 0 and not result["posted"]
        assert all(_read(db, str(i)) for i in range(11))
    fetch.assert_called_once_with("test", "10")
