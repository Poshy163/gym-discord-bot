"""Owner-only route context from synthetic iPhone exports."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from app import personal_health, personal_route_details
from app.db import Database
from app.personal_route_details import details

START = datetime(2025, 2, 1, 23, 45, tzinfo=UTC)
SCHEMA = "open-health-export/v1"


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "journal.sqlite")
    try:
        yield database
    finally:
        database.close()


def _route(db, uid=1, **changes):
    workout = {
        "id": "a" * 32, "type": "Running", "source": "Private device’s Apple Watch",
        "start": "2025-02-02T09:15:00+09:30", "end": "2025-02-02T10:15:00+09:30",
        "durationMin": 25, "route": [{"t": "2025-02-02T00:00:00Z", "lat": 1, "lon": 2}],
        **changes,
    }
    personal_health.ingest(db, uid, {"schema": SCHEMA, "workouts": [workout]})
    with db._read_snapshot() as conn:
        return conn.execute("SELECT route_id FROM apple_health_route WHERE user_id=?", (uid,)).fetchone()[0]


def _samples(db, *values, uid=1):
    rows = [{"id": f"{i:032x}", "date": (START + timedelta(seconds=s)).isoformat(),
             "qty": bpm, "source": f"Private source {i}"} for i, (s, bpm) in enumerate(values)]
    result = personal_health.ingest(db, uid, {"schema": SCHEMA, "metrics": [
        {"name": "heart_rate", "units": "count/min", "data": rows},
        {"name": "resting_heart_rate", "units": "count/min", "data": rows},
    ]})
    assert result["samples"] == 2 * len(rows)


def test_whole_workout_interval_distinct_readings_and_private_summary(db):
    rid = _route(db, activeKcal=162.4, distanceKm=3.45, avgHr=139, maxHr=189)
    _samples(db, (-1, 51), (3601, 217), (3600, 110), (0, 130), (900, 155), (900, 155), (900, 145))
    _route(db, uid=2, maxHr=210)
    _samples(db, (20, 199), uid=2)
    changes = db._connection.total_changes
    result = details(db, 1, rid)
    assert db._connection.total_changes == changes
    assert result["workout"] == {
        "started_at": START.isoformat(), "ended_at": "2025-02-02T00:45:00+00:00",
        "duration_s": 1500, "elapsed_s": 3600, "source_name": "Apple Watch",
        "distance_m": 3450, "active_kcal": 162.4, "avg_heart_rate": 139,
        "max_heart_rate": 189, "elevation_m": None, "effort": None,
    }
    assert result["heart_rate"] == {
        "samples": [[START.isoformat(), 130], ["2025-02-02T00:00:00+00:00", 145],
                    ["2025-02-02T00:00:00+00:00", 155], ["2025-02-02T00:45:00+00:00", 110]],
        "min": 110, "mean": 135, "max": 155, "count": 4, "downsampled": False,
    }
    assert all(token not in json.dumps(result) for token in ("Private", "a" * 32, rid))
    assert details(db, 2, rid) is None
    for invalid in ("", None, [], rid + "/", "f" * 32):
        assert details(db, 1, invalid) is None


def test_optional_metrics_and_no_inferred_samples(db):
    rid = _route(db, source="Private", avgHr=143)
    with db._conn() as conn:
        conn.execute("UPDATE apple_health_workout SET elevation_m=73.5, effort=6 WHERE user_id=1")
    data = details(db, 1, rid)
    assert data["workout"]["source_name"] is None
    assert data["workout"]["elevation_m"] == 73.5 and data["workout"]["effort"] == 6
    assert data["heart_rate"] == {
        "samples": [], "count": 0, "min": None, "mean": None, "max": None, "downsampled": False,
    }


def test_chart_keeps_real_endpoints_and_extrema_with_full_statistics(db, monkeypatch):
    monkeypatch.setattr(personal_route_details, "_CHART_LIMIT", 6)
    rid = _route(db)
    values = [122, 122, 80, 182, 125, 137, 166, 90, 101, 111]
    _samples(db, *((i * 360, bpm) for i, bpm in enumerate(values)))
    hr = details(db, 1, rid)["heart_rate"]
    assert hr["downsampled"] and hr["count"] == len(values)
    assert hr["mean"] == sum(values) / len(values)
    assert (hr["min"], hr["max"]) == (80, 182)
    assert [bpm for _, bpm in hr["samples"]] == [122, 80, 182, 166, 90, 111]


@pytest.mark.parametrize("end", ["bad", "2025-02-02T00:00:00", START.isoformat(), "2026-03-01T00:00:00Z"])
def test_invalid_workout_intervals_cannot_expand_the_read_window(db, end):
    rid = _route(db)
    with db._conn() as conn:
        conn.execute("UPDATE apple_health_workout SET ended_at=? WHERE user_id=1", (end,))
    assert details(db, 1, rid) is None
