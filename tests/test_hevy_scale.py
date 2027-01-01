"""Only a confirmed prior Home Assistant weigh-in can supply Hevy volume."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from app import ha_client, personal_scale
from app.db import Database, hevy_scale_weight

OWNER, OTHER = 123, 456
BASE = datetime(2024, 2, 1, 10, tzinfo=UTC)


def _read(db, start=BASE, uid=OWNER):
    with db._read_snapshot() as conn:
        return hevy_scale_weight(conn, uid, start.isoformat())


def _link(db):
    db.meta_set("personal_owner_v1", str(OWNER))
    db.hevy_link(OWNER, 12, "sealed")


def test_owner_and_active_link_required_without_manual_or_phone_fallback():
    with closing(Database(":memory:")) as db:
        earlier = BASE - timedelta(hours=1)
        db.set_bodyweight(0, OWNER, 67, earlier)
        db.set_bodyweight(0, OTHER, 88, earlier, home_assistant=True)
        db.hevy_link(OTHER, 12, "sealed")
        assert _read(db, uid=OTHER) is None
        db.meta_set("personal_owner_v1", str(OWNER))
        db.set_bodyweight(0, OWNER, 70, earlier - timedelta(days=1), home_assistant=True)
        assert _read(db) is None
        db.hevy_link(OWNER, 12, "sealed")
        with db._conn() as conn:
            conn.execute("""
                INSERT INTO phone_health_sample (user_id, sample_id, kind, started, anchor, quantity, source)
                VALUES (?, ?, 'weight_body_mass', ?, ?, 99, 'Phone')
            """, (OWNER, b"phone", earlier.timestamp(), earlier.timestamp()))
        assert _read(db, uid=OTHER) is None
        assert _read(db) == 70
        db.hevy_unlink(OWNER)
        assert _read(db) is None


def test_strict_prior_instant_across_timezones_and_same_millisecond():
    with closing(Database(":memory:")) as db:
        _link(db)
        for micros, weight in [(100003, 79), (100001, 77), (100002, 78), (0, 76)]:
            db.set_bodyweight(0, OWNER, weight, BASE.replace(microsecond=micros), home_assistant=True)
        with db._read_snapshot() as conn:
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T20:30:00.100002+10:30") == 77
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T06:00:00.100003-04:00") == 78
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T10:00:00.100002000Z") == 77
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T10:00:00.100002001Z") == 78
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T10:00:00.000001Z") == 76
            assert hevy_scale_weight(conn, OWNER, "2024-02-01T10:00:00.000Z") is None
            for invalid in (None, "", [], "2024-02-02", "2024-02-02T10:00:00", "invalid",
                            "0001-01-01T00:00:00+10:00", "9999-12-31T23:59:59Z"):
                assert hevy_scale_weight(conn, OWNER, invalid) is None
        with closing(sqlite3.connect(":memory:")) as old:
            assert hevy_scale_weight(old, OWNER, BASE.isoformat()) is None


def test_unusable_scale_times_and_invalid_latest_value_do_not_supply_a_load():
    with closing(Database(":memory:")) as db:
        _link(db)
        db.set_bodyweight(0, OWNER, 73, BASE - timedelta(hours=2), home_assistant=True)
        db.set_bodyweight(0, OWNER, 74, BASE.replace(tzinfo=None), home_assistant=True)
        db.set_bodyweight(0, OWNER, 75, BASE + timedelta(hours=2), home_assistant=True)
        assert _read(db, BASE + timedelta(minutes=30)) == 73
        db.set_bodyweight(0, OWNER, float("inf"), BASE + timedelta(minutes=1), home_assistant=True)
        assert _read(db, BASE + timedelta(minutes=30)) is None


def test_scale_import_marks_bare_id_readings_and_preserves_corrections_until_deleted(tmp_path):
    path = tmp_path / "journal.sqlite3"
    with closing(Database(path)) as db:
        _link(db)
        db.ha_link(OWNER, 0, "owner", "sensor.owner_weight")
        stamp = BASE - timedelta(hours=1)
        entry = {"measured_at": stamp, "weight_kg": 73, "key": "id:bare"}
        assert personal_scale._store(db, OWNER, [entry], 500) == (1, 0)
        assert _read(db) == 73
        original, = db.bodyweight_history(0, OWNER)
        db.correct_bodyweight(OWNER, original["id"], 74)
        assert _read(db) == 74
        assert db.delete_weighins_at(OWNER, [stamp.isoformat()]) == 1
        assert _read(db) is None
        # A stale key, replayed composition and the account's last reading
        # cannot turn a newly added manual replacement into a scale import.
        db.ha_mark_reading(OWNER, ha_client.reading_key(stamp))
        db.set_bodyweight(0, OWNER, 73, stamp)
        db.add_body_metrics(0, OWNER, {"bmi": (21, "")}, recorded_at=stamp)
        assert _read(db) is None
    with closing(Database(path)) as reopened:
        assert _read(reopened) is None


def test_upgrade_only_marks_unambiguous_measurements_and_preserves_original_timestamps(tmp_path):
    path = tmp_path / "legacy.sqlite3"

    def at(day, micros=123456):
        return BASE + timedelta(days=day, microseconds=micros)

    with closing(Database(path)) as db:
        _link(db)
        for day in range(1, 11):
            db.set_bodyweight(12, OWNER, 60 + day, at(day))
        db.add_body_metrics(12, OWNER, {"bmi": (22, "")}, at(1))
        db.ha_mark_reading(OWNER, ha_client.reading_key(at(2)))
        db.ha_link(OWNER, 12, "owner")
        db.ha_note_reading(OWNER, 63, at(3))
        db.ha_mark_synced(OWNER, at(4))
        db.ha_mark_reading(OWNER, "id:" + at(4).isoformat())
        db.ha_mark_reading(OWNER, ha_client.reading_key(at(5)) + "junk")
        db.ha_mark_reading(OTHER, ha_client.reading_key(at(6)))
        db.set_bodyweight(0, OTHER, 98, at(6))
        db.add_body_metrics(0, OTHER, {"bmi": (23, "")}, at(6))
        db.set_bodyweight(12, OWNER, 97, at(7, 567890))
        db.ha_mark_reading(OWNER, ha_client.reading_key(at(7)))
        db.set_bodyweight(12, OWNER, 96, at(8))
        db.add_body_metrics(12, OWNER, {"bmi": (24, "")}, at(8))
        db.add_body_metrics(12, OWNER, {"bmi": (25, "")}, at(9), source="manual")
        db.ha_mark_reading(OWNER, ha_client.reading_key(at(9)))
        with db._conn() as conn:
            # Model an older writer storing a local offset without changing its instant.
            local = "2024-02-11T20:30:00.123456+10:30"
            conn.execute("UPDATE bodyweights SET recorded_at=? WHERE recorded_at=?", (local, at(10).isoformat()))
            conn.execute("""
                INSERT INTO body_metrics (user_id,guild_id,metric,value,recorded_at)
                VALUES (?, 12, 'bmi', 24, ?)
            """, (OWNER, local))
            conn.execute("DROP INDEX idx_bodyweights_ha_scale")
            conn.execute("ALTER TABLE bodyweights DROP COLUMN ha_scale_at")

    with closing(Database(path)) as db:
        for day in (1, 2, 3, 10):
            assert _read(db, at(day) + timedelta(microseconds=1)) == 60 + day
        assert _read(db, at(10)) == 63
        with db._read_snapshot() as conn:
            rows = conn.execute("""
                SELECT recorded_at FROM bodyweights WHERE user_id=? AND ha_scale_at IS NOT NULL
                ORDER BY ha_scale_at
            """, (OWNER,)).fetchall()
            assert [r[0] for r in rows] == [at(1).isoformat(), at(2).isoformat(), at(3).isoformat(), local]
