"""Cold and incremental daily summaries use the same local dates and readings."""

from contextlib import closing
from datetime import UTC
from uuid import UUID
from zoneinfo import ZoneInfo

from app import personal_health as health
from app.db import Database

ADELAIDE = ZoneInfo("Australia/Adelaide")


def _add(db, number, name, value, start, end=None, *, source="iPhone", owner=42):
    sample = {"id": str(UUID(int=number)), "qty": value, "date": start, "source": source}
    if end is not None:
        sample["end"] = end
    result = health.ingest(db, owner, {
        "schema": "open-health-export/v1",
        "metrics": [{"name": name, "units": health.METRICS[name][1], "data": [sample]}],
    })
    assert result["samples"] == 1


def test_sparse_dates_and_late_overlap_across_the_repeated_adelaide_hour():
    with closing(Database(":memory:")) as db:
        _add(db, 1, "heart_rate", 68, "2024-05-01T11:00:00+09:30")
        _add(db, 2, "step_count", 2600, "2024-04-06T23:00:00+10:30", "2024-04-08T00:00:00+09:30")
        _add(db, 3, "step_count", 400, "2024-04-07T08:00:00+09:30", owner=91)
        history = health.DailyHistory()
        latest = {"date": "2024-05-01", "heart_rate": 68, "min_hr": 68, "max_hr": 68}
        assert history.read(db, 42, ADELAIDE) == {"samples": 2, "days": [
            {"date": "2024-04-06", "steps": 100},
            {"date": "2024-04-07", "steps": 2500},
            latest,
        ]}

        # The watch replaces just the repeated hour on the 25-hour day.
        # A later page also pushes the earliest contributing date backwards.
        _add(db, 4, "step_count", 10, "2024-04-07T02:00:00+10:30", "2024-04-07T02:00:00+09:30",
             source="Apple Watch")
        _add(db, 5, "apple_exercise_time", 300, "2024-04-05T23:00:00+10:30", "2024-04-07T04:00:00+09:30")
        expected = {"samples": 4, "days": [
            {"date": "2024-04-05", "exercise_minutes": 10},
            {"date": "2024-04-06", "steps": 100, "exercise_minutes": 240},
            {"date": "2024-04-07", "steps": 2410, "exercise_minutes": 50},
            latest,
        ]}
        assert history.read(db, 42, ADELAIDE) == expected
        assert health.DailyHistory().read(db, 42, ADELAIDE) == expected
        assert history.read(db, 91, ADELAIDE) == {"samples": 1, "days": [
            {"date": "2024-04-07", "steps": 400},
        ]}
        assert history.read(db, 42, UTC) == health.DailyHistory().read(db, 42, UTC)
        assert history.read(db, 42, ADELAIDE) == expected


def test_weight_corrections_follow_anchor_then_insertion_order_and_incremental_reloads():
    with closing(Database(":memory:")) as db:
        history = health.DailyHistory()
        assert history.read(db, 42, UTC) == {"samples": 0, "days": []}
        stamp = "2024-05-01T09:30:00Z"
        _add(db, 1, "weight_body_mass", 81, stamp)
        _add(db, 2, "weight_body_mass", 79, stamp)
        _add(db, 3, "weight_body_mass", 85, "2024-05-01T08:00:00Z")
        assert history.read(db, 42, UTC) == {"samples": 3, "days": [
            {"date": "2024-05-01", "weight_kg": 79},
        ]}
        _add(db, 4, "weight_body_mass", 80, stamp)
        expected = {"samples": 4, "days": [{"date": "2024-05-01", "weight_kg": 80}]}
        assert history.read(db, 42, UTC) == health.DailyHistory().read(db, 42, UTC) == expected


def test_first_read_streams_each_date_once_and_late_samples_only_rebuild_affected_days(monkeypatch):
    with closing(Database(":memory:")) as db:
        for i in range(1, 25):
            _add(db, i, "step_count", 10, f"2024-04-{i:02d}T12:00:00Z")
        queries, dates = [], []
        original = health._daily

        def daily(day, rows, bounds):
            dates.append(day.isoformat())
            return original(day, rows, bounds)

        monkeypatch.setattr(health, "_daily", daily)
        history = health.DailyHistory()
        with db._read_snapshot() as conn:
            conn.set_trace_callback(queries.append)
            expected = history.read(db, 42, UTC)
            conn.set_trace_callback(None)
        # One ordered stream plus the SQLite rowid watermark, independent of date count.
        assert len([sql for sql in queries if "phone_health_sample" in sql]) <= 2
        assert len(dates) == len(set(dates)) == 24
        dates.clear()
        assert history.read(db, 42, UTC) == expected
        assert not dates
        _add(db, 25, "step_count", 48, "2024-04-14T23:30:00Z", "2024-04-15T00:30:00Z")
        assert history.read(db, 42, UTC)["samples"] == 25
        assert dates == ["2024-04-14", "2024-04-15"]
