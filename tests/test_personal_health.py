"""Synthetic Actually Free Health Data pages, daily totals and source overlap."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from app import personal_coverage
from app import personal_health as health
from app.db import Database

OWNER = 42
OTHER = 73
DAY = "2024-06-01"
MORNING = DAY + "T08:00:00Z"
WATCH = "Apple Watch"
PHONE = "iPhone"
UNITS = {
    "heart_rate": "count/min", "resting_heart_rate": "count/min",
    "heart_rate_variability": "ms", "step_count": "count", "active_energy": "kcal",
    "apple_exercise_time": "min", "weight_body_mass": "kg",
}


@pytest.fixture
def db():
    database = Database(":memory:")
    try:
        yield database
    finally:
        database.close()


def _page(*series, **changes):
    return {"schema": "open-health-export/v1", "metrics": list(series),
            "workouts": [], "sleep": [], "deleted": [], **changes}


def _series(name, *data):
    return {"name": name, "units": UNITS[name], "data": list(data)}


def _sample(number, qty, start=MORNING, end=None, source=WATCH):
    item = {"id": str(UUID(int=number)), "qty": qty, "date": start, "source": source}
    if end is not None:
        item["end"] = end
    return item


def _sleep(number, stage, start, end, source=WATCH):
    return {"id": str(UUID(int=number)), "stage": stage, "start": start, "end": end,
            "source": source}


def _workout():
    return {"id": "FA989638-2ACF-4EF7-BAB7-A61D689D4149", "type": "Running",
            "start": MORNING, "end": DAY + "T08:30:00Z", "durationMin": 30,
            "activeKcal": 200, "route": [{"t": MORNING, "lat": 10, "lon": 10}]}


def test_wal_reports_read_committed_samples_during_an_import_then_catch_up(tmp_path):
    path = tmp_path / "health #1.sqlite3"
    history = health.DailyHistory()
    with (closing(Database(path, busy_timeout_ms=100)) as journal,
          closing(sqlite3.connect(path, timeout=0.1)) as writer):
        health.ingest(journal, OWNER, _page(_series("step_count", _sample(1, 100))))
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("""
            INSERT INTO phone_health_sample (user_id, sample_id, kind, started, anchor, quantity, source)
            SELECT user_id, ?, kind, started + 60, anchor + 60, 25, source FROM phone_health_sample
        """, (UUID(int=2).bytes,))

        def check_reports(count, steps):
            assert personal_coverage.inventory(journal, OWNER, UTC)["samples"] == count
            assert history.read(journal, OWNER, UTC) == {
                "samples": count, "days": [{"date": DAY, "steps": steps}],
            }

        check_reports(1, 100)
        writer.commit()
        check_reports(2, 125)


def test_read_only_snapshot_keeps_one_view_of_an_external_commit(tmp_path):
    path = tmp_path / "journal.sqlite3"
    with (closing(Database(path)) as journal,
          closing(Database(path, migrate=False, busy_timeout_ms=100)) as writer):
        health.ingest(journal, OWNER, _page(_series("heart_rate", _sample(1, 70))))
        query = "SELECT count(*) AS n FROM phone_health_sample"
        with journal._read_snapshot() as snapshot:
            assert snapshot.execute(query).fetchone()["n"] == 1
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                snapshot.execute("UPDATE phone_health_sample SET quantity=0")
            health.ingest(writer, OWNER, _page(_series("heart_rate", _sample(2, 90))))
            assert snapshot.execute(query).fetchone()["n"] == 1
        with journal._read_snapshot() as fresh:
            assert fresh.execute(query).fetchone()["n"] == 2


def test_import_coverage_counts_ids_across_replays_and_date_boundaries(db):
    page = _page(_series("heart_rate", _sample(1, 90), _sample(2, 100, DAY + "T16:00:00Z")),
                 workouts=[_workout()], sleep=[_sleep(3, "deep", MORNING, DAY + "T09:00:00Z")])
    tz = ZoneInfo("Australia/Adelaide")
    health.ingest(db, OWNER, page)
    health.ingest(db, OWNER, page)
    health.ingest(db, OTHER, _page(_series("heart_rate", _sample(4, 66))))
    report = personal_coverage.inventory(db, OWNER, tz)
    assert report["samples"] == 3 and report["routes"] == report["workout_ids"] == 1
    assert len(report["series"]) == 9
    series = {row["label"]: row for row in report["series"]}
    assert series["Workouts"]["count"] == series["Sleep"]["count"] == 1
    assert series["Heart rate"] == {"label": "Heart rate", "count": 2,
                                   "first": DAY, "last": "2024-06-02"}
    assert series["Steps"]["count"] == 0 and series["Steps"]["first"] is None
    assert personal_coverage.inventory(db, OTHER, UTC)["routes"] == 0
    # A sparse rowid range and a record on the batch boundary must be counted once.
    with db._conn() as c:
        c.execute("UPDATE phone_health_sample SET rowid=rowid+19999 WHERE user_id=?", (OWNER,))
    assert personal_coverage.inventory(db, OWNER, tz) == report


def test_all_nine_data_types_are_owner_bound_and_replay_safe(db):
    page = _page(
        _series("heart_rate", _sample(1, 60), _sample(2, 83)),
        _series("resting_heart_rate", _sample(3, 52)),
        _series("heart_rate_variability", _sample(4, 41.5)),
        _series("step_count", _sample(5, 801)),
        _series("active_energy", _sample(6, 323.75)),
        _series("apple_exercise_time", _sample(7, 30)),
        _series("weight_body_mass", _sample(8, 76.5)),
        sleep=[_sleep(9, "asleep", "2024-05-31T22:00:00Z", DAY + "T06:00:00Z")],
        workouts=[_workout()], user_id=OTHER,
    )
    history = health.DailyHistory()
    assert health.ingest(db, OWNER, page) == {
        "accepted": 1, "duplicates": 0, "routes": 1, "rejected": 0,
        "samples": 9, "repeated_samples": 0, "rejected_samples": 0,
    }
    # Workout energy is included in the daily energy series, so never add it twice.
    expected = {"samples": 9, "days": [{
        "date": DAY, "heart_rate": 71.5, "min_hr": 60, "max_hr": 83, "resting_hr": 52,
        "hrv_ms": 41.5, "steps": 801, "active_kcal": 323.75, "exercise_minutes": 30,
        "weight_kg": 76.5, "asleep": 480, "sleep_minutes": 480, "estimated_in_bed": 480,
    }]}
    assert history.read(db, OWNER, UTC) == expected
    assert history.read(db, OTHER, UTC) == {"samples": 0, "days": []}
    assert health.day_detail(db, OTHER, UTC, DAY, 1)["items"] == []
    assert not db.apple_health_count(OTHER)

    page["metrics"][0]["data"][0]["qty"] = 200
    page["deleted"] = [
        {"type": "workouts", "id": _workout()["id"]},
        {"type": "heart_rate", "id": str(UUID(int=1))},
    ]
    assert health.ingest(db, OWNER, page) == {
        "accepted": 0, "duplicates": 1, "routes": 0, "rejected": 0,
        "samples": 0, "repeated_samples": 9, "rejected_samples": 0,
    }
    assert history.read(db, OWNER, UTC) == expected
    assert db.apple_health_count(OWNER) == 1
    assert health.ingest(db, OTHER, page)["samples"] == 9
    assert history.read(db, OTHER, UTC)["days"][0]["max_hr"] == 200
    assert history.read(db, OWNER, UTC) == expected


def test_watch_and_phone_use_uncovered_time_and_one_instantaneous_source(db):
    page = _page(
        _series("step_count",
                _sample(1, 50, MORNING, DAY + "T08:30:00Z"),
                _sample(2, 90, DAY + "T08:10:00Z", DAY + "T08:40:00Z", PHONE),
                _sample(3, 5, DAY + "T09:00:00Z", source=PHONE),
                _sample(4, 7, DAY + "T09:00:00Z")),
        _series("active_energy",
                _sample(5, 60, MORNING, DAY + "T09:00:00Z", PHONE),
                _sample(6, 35.25, DAY + "T08:15:00Z", DAY + "T08:45:00Z")),
        _series("apple_exercise_time",
                _sample(7, 60, MORNING, DAY + "T09:00:00Z", PHONE),
                _sample(8, 30, MORNING, DAY + "T09:00:00Z")),
    )
    assert health.ingest(db, OWNER, page)["samples"] == 8
    stats = health.DailyHistory().read(db, OWNER, UTC)
    assert stats["days"] == [{"date": DAY, "steps": 87, "active_kcal": 65.25,
                               "exercise_minutes": 30}]
    assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == 8


@pytest.mark.parametrize(("kind", "field"), [
    ("step_count", "steps"), ("active_energy", "active_kcal"),
    ("apple_exercise_time", "exercise_minutes"),
])
def test_additive_summary_counts_exact_repeats_once_before_source_selection(db, kind, field):
    end = DAY + "T08:30:00Z"
    later = DAY + "T09:00:00Z"
    history = health.DailyHistory()
    original = _page(_series(kind, _sample(1, 20, MORNING, end), _sample(2, 20, MORNING, later, PHONE),
                             _sample(3, 5, later), _sample(4, 15, later)))
    health.ingest(db, OWNER, original)
    # The phone contributes 10 in the second half hour, plus both distinct
    # instantaneous values on the watch at the endpoint.
    expected = [{"date": DAY, field: 50}]
    assert history.read(db, OWNER, UTC) == {"samples": 4, "days": expected}
    repeats = _page(_series(kind, _sample(5, 20, MORNING, end), _sample(6, 20, MORNING, later, PHONE),
                            _sample(7, 5, later)))
    assert health.ingest(db, OWNER, repeats)["samples"] == 3
    assert history.read(db, OWNER, UTC) == {"samples": 7, "days": expected}
    assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == 7


def test_heart_metrics_distinguish_source_kind_value_and_both_timestamps(db):
    samples = [
        _sample(1, 60), _sample(2, 60, source=PHONE), _sample(3, 60, end=DAY + "T08:00:01Z"),
        _sample(4, 60, DAY + "T08:00:00.001Z"), _sample(5, 90),
        _sample(6, 60, DAY + "T17:30:00+09:30"),  # Matches first reading.
    ]
    page = _page(*(_series(k, *samples) for k in ("heart_rate", "resting_heart_rate", "heart_rate_variability")))
    assert health.ingest(db, OWNER, page)["samples"] == 18
    assert health.DailyHistory().read(db, OWNER, UTC) == {
        "samples": 18, "days": [{"date": DAY, "heart_rate": 66, "min_hr": 60, "max_hr": 90,
                                  "resting_hr": 66, "hrv_ms": 66}],
    }
    assert len(health.day_detail(db, OWNER, UTC, DAY, 1)["items"]) == 18


def test_repeated_interval_across_midnight_keeps_rounding_and_all_raw_records(db):
    start, end = DAY + "T23:45:00Z", "2024-06-02T00:45:00Z"
    history = health.DailyHistory()
    for n in (1, 2):
        health.ingest(db, OWNER, _page(_series("step_count", _sample(n, 121, start, end))))
        assert history.read(db, OWNER, UTC) == {
            "samples": n, "days": [{"date": DAY, "steps": 30}, {"date": "2024-06-02", "steps": 91}],
        }
        assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == n


def test_watch_interval_covers_its_start_but_not_its_end(db):
    end = DAY + "T08:05:00Z"
    page = _page(_series(
        "step_count", _sample(1, 100, MORNING, end),
        _sample(2, 40, MORNING, source=PHONE),
        _sample(3, 50, DAY + "T08:04:59Z", source=PHONE),
        _sample(4, 110, end, source=PHONE), _sample(5, 6, end, source=PHONE),
    ))
    history = health.DailyHistory()
    assert health.ingest(db, OWNER, page)["samples"] == 5
    assert health.ingest(db, OWNER, page)["repeated_samples"] == 5
    # Both distinct phone samples at the endpoint count.
    assert history.read(db, OWNER, UTC)["days"] == [{"date": DAY, "steps": 216}]
    # If another Watch interval starts there, it wins from that instant.
    next_interval = _sample(6, 25, end, DAY + "T08:06:00Z")
    health.ingest(db, OWNER, _page(_series("step_count", next_interval)))
    assert history.read(db, OWNER, UTC)["days"] == [{"date": DAY, "steps": 125}]
    assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == 6


@pytest.mark.parametrize(("kind", "field"), [
    ("step_count", "steps"), ("active_energy", "active_kcal"),
    ("apple_exercise_time", "exercise_minutes"),
])
def test_zero_readings_remain_visible_but_do_not_mask_a_positive_source(db, kind, field):
    end = DAY + "T08:10:00Z"
    later = DAY + "T09:00:00Z"
    history = health.DailyHistory()
    health.ingest(db, OWNER, _page(_series(kind, _sample(1, 0, MORNING, end), _sample(2, 0, later))))
    assert history.read(db, OWNER, UTC)["days"] == [{"date": DAY, field: 0}]
    health.ingest(db, OWNER, _page(_series(kind, _sample(3, 10, MORNING, end, PHONE),
                                            _sample(4, 5, later, source=PHONE))))
    assert history.read(db, OWNER, UTC) == {"days": [{"date": DAY, field: 15}], "samples": 4}
    assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == 4


def test_midnight_steps_are_proportional_but_only_one_raw_record(db):
    steps = _sample(1, 121, DAY + "T23:45:00Z", "2024-06-02T00:45:00Z")
    health.ingest(db, OWNER, _page(_series("step_count", steps)))
    assert health.DailyHistory().read(db, OWNER, UTC) == {
        "samples": 1,
        "days": [{"date": DAY, "steps": 30}, {"date": "2024-06-02", "steps": 91}],
    }
    detail = health.day_detail(db, OWNER, UTC, DAY, 1)
    assert detail["total"] == 1 and detail["items"][0]["value"] == 121
    assert not health.day_detail(db, OWNER, UTC, "2024-06-02", 1)["total"]


def test_watch_updates_both_cached_dates_and_late_overlap_keeps_phone_remainder(db):
    history = health.DailyHistory()
    start, end = DAY + "T23:30:00Z", "2024-06-02T00:30:00Z"
    watch_start, watch_end = DAY + "T23:45:00Z", "2024-06-02T00:15:00Z"

    def add_steps(sample):
        health.ingest(db, OWNER, _page(_series("step_count", sample)))
        return [r["steps"] for r in history.read(db, OWNER, UTC)["days"]]

    assert add_steps(_sample(1, 120, start, end, PHONE)) == [60, 60]
    assert add_steps(_sample(2, 30, watch_start, watch_end)) == [45, 45]
    assert add_steps(_sample(3, 15, watch_end, end)) == [45, 30]
    assert history.read(db, OWNER, UTC)["samples"] == 3
    assert history.read(db, OTHER, UTC) == {"days": [], "samples": 0}
    assert history.read(db, OWNER, UTC)["days"][1]["steps"] == 30


def test_energy_and_exercise_share_actual_elapsed_seconds_on_short_dst_day(db):
    tz = ZoneInfo("Australia/Adelaide")
    start, end = "2024-10-05T23:00:00+09:30", "2024-10-07T01:00:00+10:30"
    health.ingest(db, OWNER, _page(
        _series("active_energy", _sample(1, 250, start, end)),
        _series("apple_exercise_time", _sample(2, 50, start, end)),
    ))
    assert health.DailyHistory().read(db, OWNER, tz) == {
        "samples": 2, "days": [
            {"date": "2024-10-05", "active_kcal": 10, "exercise_minutes": 2},
            {"date": "2024-10-06", "active_kcal": 230, "exercise_minutes": 46},
            {"date": "2024-10-07", "active_kcal": 10, "exercise_minutes": 2},
        ],
    }


def test_cumulative_seven_day_limit_and_exact_midnight_cutoff(db):
    start = DAY + "T00:00:00Z"
    page = _page(_series("step_count", _sample(1, 700, start, "2024-06-08T00:00:00Z"),
                         _sample(2, 100, start, "2024-06-08T00:00:01Z")))
    result = health.ingest(db, OWNER, page)
    assert result["samples"] == result["rejected_samples"] == 1
    days = health.DailyHistory().read(db, OWNER, UTC)["days"]
    assert days == [{"date": f"2024-06-{day:02d}", "steps": 100} for day in range(1, 8)]


def test_staged_sleep_wins_over_asleep_and_in_bed_is_separate(db):
    stages = [
        _sleep(1, "inBed", "2024-05-31T22:30:00Z", DAY + "T06:30:00Z", PHONE),
        _sleep(2, "asleep", "2024-05-31T23:00:00Z", DAY + "T06:00:00Z", PHONE),
        _sleep(3, "core", "2024-05-31T23:30:00Z", DAY + "T01:00:00Z"),
        _sleep(4, "deep", DAY + "T01:00:00Z", DAY + "T02:00:00Z"),
        _sleep(5, "rem", DAY + "T02:00:00Z", DAY + "T03:00:00Z"),
        _sleep(6, "awake", DAY + "T03:00:00Z", DAY + "T03:30:00Z"),
        _sleep(7, "inBed", DAY + "T23:00:00Z", "2024-06-02T01:00:00Z"),
    ]
    assert health.ingest(db, OWNER, _page(sleep=stages))["samples"] == 7
    assert health.DailyHistory().read(db, OWNER, UTC)["days"] == [
        {"date": DAY, "in_bed": 480, "asleep": 180, "core": 90, "deep": 60,
         "rem": 60, "awake": 30, "sleep_minutes": 390,
         "bed_comparison": {"estimate": 420, "phone": 480}},
        {"date": "2024-06-02", "in_bed": 120},
    ]
    detail = health.day_detail(db, OWNER, UTC, DAY, 1)
    assert detail["total"] == 6
    assert {"type": "Sleep · In bed", "source": PHONE, "value": 480, "unit": "min",
            "start": "2024-05-31T22:30:00+00:00", "end": DAY + "T06:30:00+00:00"} in detail["items"]


def test_estimate_comparison_holds_out_bed_and_uses_each_device_union(db):
    stages = [
        _sleep(1, "core", DAY + "T01:00:00Z", DAY + "T02:00:00Z"),
        _sleep(2, "awake", DAY + "T02:00:00Z", DAY + "T02:08:00Z"),
        _sleep(3, "deep", DAY + "T02:08:00Z", DAY + "T03:00:00Z"),
    ]
    bed = [
        _sleep(4, "inBed", DAY + "T00:30:00Z", DAY + "T02:00:00Z", "Private iPhone"),
        _sleep(5, "inBed", DAY + "T00:45:00Z", DAY + "T02:15:00Z", PHONE),
        _sleep(6, "inBed", DAY + "T01:10:00Z", DAY + "T03:00:00Z", WATCH),
        _sleep(7, "inBed", DAY + "T02:20:00Z", DAY + "T03:10:00Z", "Other tracker"),
    ]
    history = health.DailyHistory()
    health.ingest(db, OWNER, _page(sleep=stages))
    prior = history.read(db, OWNER, UTC)["days"][0]["estimated_in_bed"]
    health.ingest(db, OWNER, _page(sleep=bed))
    day = history.read(db, OWNER, UTC)["days"][0]
    assert day["in_bed"] == 160 and day["sleep_minutes"] == 112 and prior == 120
    assert day["bed_comparison"] == {"estimate": prior, "watch": 110, "phone": 105}
    assert "estimated_in_bed" not in day and "Private" not in str(day)
    assert history.read(db, OTHER, UTC)["days"] == []


def test_in_bed_estimate_counts_only_covered_sleep_and_interior_awake_minutes(db):
    def stage(i, name, start, end, source=WATCH):
        return _sleep(i, name, f"{DAY}T{start}:00Z", f"{DAY}T{end}:00Z", source)

    stages = [
        stage(1, "awake", "00:00", "00:30"),
        stage(2, "core", "00:30", "01:00"),
        stage(3, "awake", "01:00", "01:10"),
        stage(4, "awake", "01:05", "01:15"),  # Overlap, including an exact repeat.
        stage(5, "awake", "01:05", "01:15"),
        stage(6, "deep", "01:15", "02:00"),
        stage(7, "asleep", "00:30", "02:00", PHONE),
        stage(8, "awake", "02:00", "02:15"),
        stage(9, "awake", "09:00", "09:05"),
        stage(10, "rem", "09:05", "09:35"),
        stage(11, "awake", "09:35", "10:00"),
    ]
    assert health.ingest(db, OWNER, _page(sleep=stages[::-1]))["samples"] == len(stages)
    daily = health.DailyHistory().read(db, OWNER, UTC)
    assert daily == {"samples": 11, "days": [{
        "date": DAY, "core": 30, "deep": 45, "rem": 30, "awake": 90,
        "sleep_minutes": 105, "estimated_in_bed": 120,
    }]}
    detail = health.day_detail(db, OWNER, UTC, DAY, 1)
    assert detail["total"] == 11
    assert all(item["type"] != "Sleep · In bed" for item in detail["items"])


def test_late_in_bed_reading_replaces_estimate_and_awake_alone_stays_blank(db):
    history = health.DailyHistory()
    page = _page(sleep=[
        _sleep(1, "inBed", "2024-05-30T23:00:00Z", "2024-05-31T07:00:00Z"),
        _sleep(2, "core", "2024-05-31T23:00:00Z", DAY + "T01:00:00Z"),
        _sleep(3, "awake", DAY + "T01:00:00Z", DAY + "T01:05:00Z"),
        _sleep(4, "awake", "2024-06-02T01:00:00Z", "2024-06-02T01:05:00Z"),
    ])
    health.ingest(db, OWNER, page)
    assert history.read(db, OWNER, UTC)["days"] == [
        {"date": "2024-05-31", "in_bed": 480},
        {"date": DAY, "core": 120, "awake": 5, "sleep_minutes": 120, "estimated_in_bed": 120},
        {"date": "2024-06-02", "awake": 5},
    ]
    # Closing the interval in a new batch adds five minutes of recorded wakefulness.
    batch = _page(sleep=[_sleep(5, "deep", DAY + "T01:05:00Z", DAY + "T02:00:00Z")])
    health.ingest(db, OWNER, batch)
    assert history.read(db, OWNER, UTC)["days"][1]["estimated_in_bed"] == 180
    health.ingest(db, OWNER, _page(sleep=[
        _sleep(6, "inBed", "2024-05-31T22:30:00Z", DAY + "T02:10:00Z", PHONE),
    ]))
    assert health.ingest(db, OWNER, page)["repeated_samples"] == 4
    result = history.read(db, OWNER, UTC)
    assert result["samples"] == 6
    assert result["days"][1] == {"date": DAY, "core": 120, "deep": 55, "awake": 5,
                                "sleep_minutes": 175, "in_bed": 220,
                                "bed_comparison": {"estimate": 180, "phone": 220}}


def test_estimate_uses_actual_elapsed_time_on_adelaide_clock_change(db):
    tz = ZoneInfo("Australia/Adelaide")
    health.ingest(db, OWNER, _page(sleep=[
        _sleep(1, "core", "2024-10-05T23:00:00+09:30", "2024-10-06T01:55:00+09:30"),
        _sleep(2, "awake", "2024-10-06T01:55:00+09:30", "2024-10-06T03:05:00+10:30"),
        _sleep(3, "rem", "2024-10-06T03:05:00+10:30", "2024-10-06T04:00:00+10:30"),
    ]))
    assert health.DailyHistory().read(db, OWNER, tz)["days"] == [
        {"date": "2024-10-06", "core": 175, "awake": 10, "rem": 55, "sleep_minutes": 230,
         "estimated_in_bed": 240},
    ]


def test_zero_epoch_is_a_valid_sleep_end(db):
    sleep = _sleep(1, "core", "1969-12-31T23:00:00Z", "1970-01-01T00:00:00Z")
    health.ingest(db, OWNER, _page(sleep=[sleep]))
    assert health.DailyHistory().read(db, OWNER, UTC)["days"] == [
        {"date": "1970-01-01", "core": 60, "sleep_minutes": 60, "estimated_in_bed": 60},
    ]


def test_history_cache_catches_up_across_full_batches_and_is_stable_on_replay(db):
    history = health.DailyHistory()
    for offset in (0, 5000):
        entries = [_sample(i, 64) for i in range(offset + 1, offset + 5001)]
        result = health.ingest(db, OWNER, _page(_series("heart_rate", *entries)))
        assert result["samples"] == 5000
    last = _page(_series("resting_heart_rate", _sample(10001, 54)))
    health.ingest(db, OWNER, last)
    expected = {"samples": 10001, "days": [
        {"date": DAY, "heart_rate": 64, "min_hr": 64, "max_hr": 64, "resting_hr": 54},
    ]}
    assert history.read(db, OWNER, UTC) == expected
    assert health.ingest(db, OWNER, last)["repeated_samples"] == 1
    assert history.read(db, OWNER, UTC) == expected


def test_adelaide_spring_forward_and_late_samples_invalidate_correct_day(db):
    tz = ZoneInfo("Australia/Adelaide")
    history = health.DailyHistory()
    # The October 6 local day is 23 hours, between UTC 14:30 and 13:30.
    rows = [
        _sample(1, 1, "2024-10-05T14:29:59Z"),
        _sample(2, 2, "2024-10-05T14:30:00Z"),
        _sample(3, 4, "2024-10-06T13:29:59Z"),
        _sample(4, 8, "2024-10-06T13:30:00Z"),
    ]
    assert history.read(db, OWNER, tz)["samples"] == 0
    health.ingest(db, OWNER, _page(_series("step_count", *rows)))
    assert history.read(db, OWNER, tz)["days"] == [
        {"date": "2024-10-05", "steps": 1},
        {"date": "2024-10-06", "steps": 6},
        {"date": "2024-10-07", "steps": 8},
    ]
    assert health.day_detail(db, OWNER, tz, "2024-10-06", 1)["total"] == 2
    late = _sample(5, 16, "2024-10-06T03:05:00+10:30")
    result = health.ingest(db, OWNER, _page(_series("step_count", rows[1], late)))
    assert result["samples"] == result["repeated_samples"] == 1
    assert history.read(db, OWNER, tz)["days"][1]["steps"] == 22
    assert history.read(db, OWNER, UTC)["days"] == [
        {"date": "2024-10-05", "steps": 19},
        {"date": "2024-10-06", "steps": 12},
    ]
    assert history.read(db, OWNER, tz)["samples"] == 5


def test_weight_overlay_uses_inclusive_30_minutes_without_losing_raw_samples(db):
    def at(offset):
        return (datetime.fromisoformat(MORNING) + timedelta(seconds=offset)).isoformat()

    initial = [{"id": 19, "weight_kg": 80, "recorded_at": at(0), "body_fat": 23}]
    offsets = (-1801, -1800, 1800, 1801, 3601, 3602)
    rows = [_sample(i, 70 + i, at(delta)) for i, delta in enumerate(offsets, start=1)]
    page = _page(_series("weight_body_mass", *rows))
    health.ingest(db, OWNER, page)
    assert health.merge_weights(db, OTHER, initial) == initial
    merged = health.merge_weights(db, OWNER, initial)
    assert [w["weight_kg"] for w in merged] == [71, 80, 74, 76]
    assert merged[1] == initial[0] and len(initial) == 1
    assert all(w["phone"] and w["id"] < 0 for w in merged if w != initial[0])
    assert health.merge_weights(db, OWNER, initial + [
        {"id": 20, "weight_kg": 90, "recorded_at": at(2400)},
    ]) == [merged[0], initial[0], {"id": 20, "weight_kg": 90, "recorded_at": at(2400)}]
    assert db.bodyweight_history(0, OWNER) == []
    assert health.DailyHistory().read(db, OWNER, UTC) == {
        "samples": 6, "days": [{"date": DAY, "weight_kg": 76}],
    }
    assert health.day_detail(db, OWNER, UTC, DAY, 1)["total"] == 6


def test_same_time_weight_correction_wins_in_both_views_without_replacing_scale(db):
    first = _page(_series("weight_body_mass", _sample(1, 81)))
    corrected = _page(_series("weight_body_mass", _sample(2, 79, DAY + "T17:30:00+09:30")))
    history = health.DailyHistory()
    health.ingest(db, OWNER, first)
    assert history.read(db, OWNER, UTC)["days"][0]["weight_kg"] == 81
    health.ingest(db, OWNER, corrected)
    assert health.ingest(db, OWNER, first)["repeated_samples"] == 1
    assert history.read(db, OWNER, UTC) == {"days": [{"date": DAY, "weight_kg": 79}], "samples": 2}
    assert [row["weight_kg"] for row in health.merge_weights(db, OWNER, [])] == [79]
    assert [row["value"] for row in health.day_detail(db, OWNER, UTC, DAY, 1)["items"]] == [79, 81]
    scale = {"id": 19, "weight_kg": 80, "recorded_at": MORNING}
    assert health.merge_weights(db, OWNER, [scale]) == [scale]
    # A new correction may intentionally restore the original value.
    health.ingest(db, OWNER, _page(_series("weight_body_mass", _sample(3, 81))))
    assert history.read(db, OWNER, UTC) == {"days": [{"date": DAY, "weight_kg": 81}], "samples": 3}
    assert [row["weight_kg"] for row in health.merge_weights(db, OWNER, [])] == [81]


def test_raw_pages_are_stable_and_owner_scoped(db):
    rows = [_sample(i, i) for i in range(1, 52)]
    health.ingest(db, OWNER, _page(_series("heart_rate", *rows)))
    health.ingest(db, OTHER, _page(_series("heart_rate", _sample(1, 200))))
    first = health.day_detail(db, OWNER, UTC, DAY, "1")
    assert (first["total"], first["page"], first["pages"]) == (51, 1, 2)
    assert [item["value"] for item in first["items"]] == list(range(51, 1, -1))
    second = health.day_detail(db, OWNER, UTC, DAY, 2)
    assert second["items"] == [{"type": "Heart rate", "start": DAY + "T08:00:00+00:00",
                                "end": None, "source": WATCH, "unit": "bpm", "value": 1}]
    assert not health.day_detail(db, OWNER, UTC, DAY, 3)["items"]


@pytest.mark.parametrize(("day", "page"), [
    ("2024-02-30", "1"), ("bad", "1"), (DAY, "0"), (DAY, "1000001"), (DAY, []), ([], 1),
])
def test_bad_detail_requests(db, day, page):
    with pytest.raises(ValueError, match="valid day and page"):
        health.day_detail(db, OWNER, UTC, day, page)


def test_malformed_or_unsupported_envelopes_do_not_partially_write(db):
    valid = _series("step_count", _sample(1, 12))
    bad = [
        None, [], {}, _page(schema=[]), _page(test=True), _page(metrics={}),
        _page(workouts={}), _page(sleep="bad"), _page(*[valid] * 101),
        _page(valid, None), _page(valid, {**valid, "data": {}}),
        _page(valid, {**valid, "name": []}), _page(valid, {**valid, "name": "unknown"}),
        _page(valid, {**valid, "units": "m"}), _page(valid, {**valid, "units": []}),
        _page(_series("step_count", *[_sample(2, 2)] * 5000)),
    ]
    for page in bad:
        if isinstance(page, dict):
            page.setdefault("schema", "invalid")
            if isinstance(page.get("workouts"), list):
                page["workouts"].append(_workout())
        with pytest.raises(ValueError):
            health.ingest(db, OWNER, page)
    assert health.DailyHistory().read(db, OWNER, UTC)["samples"] == 0
    assert db.apple_health_count(OWNER) == 0


def test_bad_individual_samples_are_counted_and_valid_siblings_survive(db):
    good = _sample(1, 60)
    bad = [
        None, [], {}, {**good, "date": []}, {**good, "date": "2024-06-01T01:00:00"},
        {**good, "date": "2999-01-01T01:00:00Z"}, {**good, "end": DAY + "T07:00:00Z"},
        {**good, "id": "invalid"}, {**good, "id": []}, {**good, "source": "a" * 257},
        {**good, "source": []}, {**good, "source": "\ud800"}, {**good, "source": "\0"},
        *[{**good, "qty": value} for value in (True, 0, -1, 501, 10**500, [], float("nan"), float("inf"))],
    ]
    valid = _sleep(3, "awake", MORNING, DAY + "T08:01:00Z")
    invalid_sleep = [
        {}, {**valid, "stage": "invalid"}, {**valid, "stage": []},
        {**valid, "end": MORNING}, {**valid, "end": "2024-06-09T08:00:00Z"},
    ]
    result = health.ingest(db, OWNER, _page(
        _series("heart_rate", *bad, good, good), _series("step_count", _sample(1, 0)),
        sleep=[*invalid_sleep, valid], workouts=[{"id": []}, _workout()],
    ))
    assert result == {
        "samples": 3, "repeated_samples": 1, "rejected_samples": len(bad) + len(invalid_sleep),
        "accepted": 1, "duplicates": 0, "routes": 1, "rejected": 1,
    }
    assert health.DailyHistory().read(db, OWNER, UTC)["samples"] == 3
