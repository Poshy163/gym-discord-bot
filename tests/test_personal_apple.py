"""Local HealthKit imports preserve existing workouts, links and profile boundaries."""

import json
import re
import zlib
from dataclasses import asdict
from datetime import UTC

import pytest

from app import apple_health, personal
from app.db import Database
from app.personal_apple import get_route, import_phone

RUN_ID = "62D4D83A-6F02-4649-B0CE-5B7C10102BA1"
OTHER_ID = "35A30E13-1580-401D-A8ED-6B627DAEC01C"
POINT = {"t": "2024-08-02T22:45:01Z", "lat": -34.12, "lon": 138.12, "alt": 5.1}


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "journal.sqlite3")
    try:
        yield database
    finally:
        database.close()


def _run(**changes):
    return {
        "id": RUN_ID,
        "type": "Running",
        "start": "2024-08-03T08:15:00+09:30",
        "end": "2024-08-03T09:15:00+09:30",
        "durationMin": 29,
        **changes,
    }


def _page(*workouts, **changes):
    return {
        "schema": "open-health-export/v1",
        "workouts": list(workouts),
        "metrics": [], "sleep": [], "deleted": [],
        **changes,
    }


def _apple(db, uid=42):
    return personal.summary(db, uid, UTC)["apple"]


def test_pauses_summary_only_and_owner_isolation(db, caplog):
    workout = _run(
        source="Apple Watch", activeKcal=341.7, distanceKm=8.04,
        avgHr=145.1, maxHr=177, user_id=77,
        metadata={"token": "private-token"}, weight_kg=80, elevation_m=130, effort=5,
    )
    data = _page(workout, user_id=77, metrics=[{"name": "weight_body_mass"}],
                 sleep=[{"stage": "deep"}], deleted=[{"type": "workouts", "id": RUN_ID}])
    assert import_phone(db, -1, data) == {"accepted": 1, "duplicates": 0, "rejected": 0}
    assert db.apple_health_count(77) == 0
    assert db.apple_health_get(-1) is None
    assert db.bodyweight_history(0, -1) == []
    row = dict(db.apple_health_recent(-1)[0])
    assert row["effort"] is row["elevation_m"] is None
    assert row["message_id"] is row["channel_id"] is None
    assert _apple(db, -1) == [{
        "activity": "Running", "started_at": "2024-08-02T22:45:00+00:00",
        "ended_at": "2024-08-02T23:45:00+00:00", "duration_s": 1740,
        "source_name": "Apple Watch", "distance_m": 8040, "active_kcal": 341.7,
        "avg_heart_rate": 145.1, "max_heart_rate": 177, "has_route": False,
    }]
    with db._conn() as conn:
        alias = dict(conn.execute("SELECT * FROM apple_health_phone_id").fetchone())
    for value in ("private-", RUN_ID.lower()):
        assert value not in (str(row) + str(alias) + caplog.text).lower()
    assert import_phone(db, 77, data)["accepted"] == 1
    assert db.apple_health_count(77) == db.apple_health_count(-1) == 1


def test_replays_with_different_ids_offsets_labels_and_rounding(db):
    replay = _run(
        id=OTHER_ID, type="Outdoor Run", durationMin=25,
        start="2024-08-02T22:45:00.768Z", end="2024-08-02T23:45:00.121Z",
    )
    different_end = _run(id="A" * 32, end="2024-08-03T09:15:01+09:30")
    result = import_phone(db, 42, _page(_run(), replay, different_end))
    assert result == {"accepted": 2, "duplicates": 1, "rejected": 0}
    # A new spelling of the second UUID must still resolve to the first record.
    shifted = _run(id=OTHER_ID.lower().replace("-", ""), start="2024-08-02T22:45:01Z",
                   source="Apple Watch", avgHr=145, distanceKm=0, route=[POINT])
    assert import_phone(db, 42, _page(shifted)) == {
        "accepted": 0, "duplicates": 1, "rejected": 0, "routes": 1,
    }
    assert db.apple_health_count(42) == 2
    original, = [r for r in _apple(db) if r["has_route"]]
    assert original["ended_at"] == "2024-08-02T23:45:00+00:00"
    assert original["duration_s"] == 1740 and original["distance_m"] == 0
    assert original["activity"] == "Running" and original["avg_heart_rate"] == 145
    assert import_phone(db, 42, _page(_run(avgHr=100, distanceKm=7)))["duplicates"] == 1
    assert original in _apple(db)


def test_unrelated_simultaneous_sports_keep_separate_routes_and_measurements(db):
    swim_point = dict(POINT, lon=137)
    page = _page(
        _run(route=[POINT], distanceKm=5),
        _run(id=OTHER_ID, type="Swimming", route=[swim_point], distanceKm=1),
        _run(id="B" * 32, type="Swim", avgHr=126),
    )
    assert import_phone(db, 42, page) == {
        "accepted": 2, "duplicates": 1, "rejected": 0, "routes": 2,
    }
    assert import_phone(db, 42, page)["duplicates"] == 3
    activities = {w["activity"]: w for w in _apple(db)}
    run, swim = activities["Running"], activities["Swimming"]
    assert run["distance_m"] == 5000 and run["avg_heart_rate"] is None
    assert swim["distance_m"] == 1000 and swim["avg_heart_rate"] == 126
    assert get_route(db, 42, run["route_id"]) == [POINT]
    assert get_route(db, 42, swim["route_id"]) == [swim_point]


def test_same_sport_and_times_keep_conflicting_recordings_separate(db):
    watch = _run(source="Watch", distanceKm=0.9, activeKcal=20, route=[POINT])
    other = _run(id=OTHER_ID, source="Phone", distanceKm=4, activeKcal=350,
                 route=[dict(POINT, lon=137)])
    assert import_phone(db, 42, _page(watch, other)) == {
        "accepted": 2, "duplicates": 0, "rejected": 0, "routes": 2,
    }
    assert import_phone(db, 42, _page(other, watch))["duplicates"] == 2
    # A known UUID still identifies its original recording despite a correction.
    assert import_phone(db, 42, _page(_run(distanceKm=4, activeKcal=350, avgHr=90)))["duplicates"] == 1
    rows = {w["source_name"]: w for w in _apple(db)}
    assert {(w["distance_m"], w["active_kcal"], w["avg_heart_rate"]) for w in rows.values()} == {
        (900, 20, 90), (4000, 350, None),
    }
    assert get_route(db, 42, rows["Watch"]["route_id"]) == watch["route"]
    assert get_route(db, 42, rows["Phone"]["route_id"]) == other["route"]


@pytest.mark.parametrize(("distance", "energy"), [
    (0.904, 20.1), (4, None), (None, 350), (4, 21), (0.95, 350),
])
def test_exact_time_match_tolerates_rounding_missing_or_one_conflicting_metric(db, distance, energy):
    result = import_phone(db, 42, _page(
        _run(source="Watch", distanceKm=0.9, activeKcal=20),
        _run(id=OTHER_ID, source="Phone", distanceKm=distance, activeKcal=energy),
    ))
    assert result == {"accepted": 1, "duplicates": 1, "rejected": 0}


def _paused_pair(db):
    old = apple_health.parse_workout({
        "activity": "Cycling", "uuid": "historical", "duration_s": 3010,
        "started_at": "2024-08-02T22:45:00Z", "ended_at": "2024-08-02T23:40:00Z",
        "source_name": "Example Watch", "distance_m": 7345.6, "active_kcal": 210.42,
    })
    db.apple_health_add_workout(42, **asdict(old))
    return _run(type="Cycling", source="Example Watch", durationMin=50.17,
                activeKcal=210.4, distanceKm=7.35, avgHr=126, maxHr=153, route=[POINT])


def test_paused_recording_matches_legacy_summary_despite_end_time_difference(db):
    incoming = _paused_pair(db)
    assert import_phone(db, 42, _page(incoming))["duplicates"] == 1
    assert db.apple_health_count(42) == 1
    ride, = _apple(db)
    assert ride["active_kcal"] == 210.42 and ride["distance_m"] == 7345.6
    assert ride["avg_heart_rate"] == 126 and ride["max_heart_rate"] == 153
    assert get_route(db, 42, ride["route_id"]) == [POINT]


@pytest.mark.parametrize(("energy", "duplicates"), [(210.52, 1), (210.53, 0)])
def test_paused_recording_includes_tenth_kcal_rounding_boundary(db, energy, duplicates):
    incoming = dict(_paused_pair(db), activeKcal=energy)
    assert import_phone(db, 42, _page(incoming))["duplicates"] == duplicates


def test_already_saved_pair_groups_on_read_and_retains_both_sources(db):
    incoming = _paused_pair(db)
    # Simulate a previous version that stored the incoming record separately.
    import_phone(db, 42, _page(dict(incoming, source="Unrelated")))
    assert len(_apple(db)) == 2
    with db._conn() as conn:
        conn.execute("UPDATE apple_health_workout SET source_name='Example Watch' WHERE user_id=42")
    ride, = _apple(db)
    assert ride["avg_heart_rate"] == 126 and ride["max_heart_rate"] == 153
    assert get_route(db, 42, ride["route_id"]) == [POINT]
    assert import_phone(db, 42, _page(incoming))["duplicates"] == 1
    assert len(_apple(db)) == 1 and db.apple_health_count(42) == 2


@pytest.mark.parametrize("change", [
    {"source": "Other Watch"}, {"type": "Walking"}, {"durationMin": 42},
    {"activeKcal": 55}, {"distanceKm": 1}, {"distanceKm": None}, {"activeKcal": None},
])
def test_different_end_needs_independent_corroboration(db, change):
    incoming = _paused_pair(db)
    assert import_phone(db, 42, _page({**incoming, **change}))["accepted"] == 1
    assert len(_apple(db)) == 2


@pytest.mark.parametrize(("old_label", "phone_label"), [
    ("Workout", "Running"),
    ("High Intensity Interval Training", "HIIT"),
    ("HKWorkoutActivityTypeSwimBikeRun", "Multisport"),
    ("Indoor Cycling", "Cycling"),
])
def test_matching_legacy_labels_are_enriched_only_with_the_same_sport(db, old_label, phone_label):
    old = apple_health.parse_workout({**_run(), "id": "legacy", "type": old_label})
    db.apple_health_add_workout(42, **asdict(old))
    assert import_phone(db, 42, _page(_run(type=phone_label, avgHr=128)))["duplicates"] == 1
    assert import_phone(db, 42, _page(_run(id=OTHER_ID, type="Yoga", avgHr=78)))["accepted"] == 1
    assert {w["activity"]: w["avg_heart_rate"] for w in _apple(db)} == {old_label: 128, "Yoga": 78}


def test_legacy_uuid_duplicate_preserves_shortcut_record_and_link(db):
    db.apple_health_link(42, apple_health.token_hash("legacy-token"))
    old = apple_health.parse_workout({
        "activity": "Outdoor Run", "uuid": "legacy-key", "duration_s": 3600,
        "started_at": "2024-08-02T22:45:00.998Z", "ended_at": "2024-08-02T23:45:00.853Z",
        "elevation_m": 230, "distance_m": 5356.851,
    })
    db.apple_health_add_workout(42, **asdict(old))
    previous = dict(db.apple_health_recent(42)[0])
    link = dict(db.apple_health_get(42))
    response = import_phone(db, 42, _page(
        _run(distanceKm=5.357, route=[POINT]),
        _run(id=OTHER_ID, start="2024-08-03T08:15:01+09:30"),
    ))
    assert response == {"accepted": 1, "duplicates": 1, "rejected": 0, "routes": 1}
    assert dict(db.apple_health_recent(42)[-1]) == previous
    assert dict(db.apple_health_get(42)) == link
    assert get_route(db, 42, _apple(db)[-1]["route_id"]) == [POINT]


def test_old_lowercase_shortcut_id_and_shifted_times(db):
    old = apple_health.parse_workout({
        "activity": "Run", "uuid": RUN_ID.lower(), "duration_s": 3600,
        "started_at": "2024-08-02T22:45:01Z", "ended_at": "2024-08-02T23:45:01Z",
    })
    db.apple_health_add_workout(42, **asdict(old))
    assert import_phone(db, 42, _page(_run(avgHr=116)))["duplicates"] == 1
    assert _apple(db)[0]["avg_heart_rate"] == 116
    unrelated = _run(start="2024-08-02T21:45:00Z", end="2024-08-02T22:45:00Z",
                     route=[dict(POINT, t="2024-08-02T22:00:00Z")])
    assert import_phone(db, 42, _page(unrelated))["routes"] == 0
    assert db.apple_health_count(42) == 1 and not _apple(db)[0]["has_route"]


def test_short_and_independently_rounded_durations(db):
    short = _run(durationMin=0.01, end="2024-08-02T22:45:01Z", route=[POINT])
    rounded = _run(durationMin=60.02, id=OTHER_ID)
    assert import_phone(db, 42, _page(short, rounded))["accepted"] == 2
    assert sorted(w["duration_s"] for w in _apple(db)) == [1, 3600]


def test_invalid_records_never_prevent_valid_siblings(db):
    invalid = [
        None, [], {}, _run(type={}), _run(type=" "), _run(type="x" * 101),
        _run(source=True), _run(type="\ud800"), _run(source="\0"),
        _run(start="2024-08-02T22:45:00"), _run(end="bad"),
        _run(end="2024-08-02T22:40:00Z"), _run(end="2024-08-15T09:15:00Z"),
        _run(durationMin=None), _run(durationMin=60.1), _run(durationMin=False),
        _run(durationMin=0), _run(durationMin=float("nan")), _run(distanceKm=-5),
        _run(distanceKm=True), _run(avgHr=301), _run(activeKcal=float("inf")),
        _run(activeKcal=10**500), _run(source=["private"]), _run(maxHr=310),
        _run(id=None), _run(id="wrong"), _run(id=[]), _run(id={}), _run(maxHr=[]),
        _run(start=[]), _run(end={}), _run(durationMin=[]), _run(distanceKm=[]),
    ]
    result = import_phone(db, 42, _page(*invalid, _run(), _run()))
    assert result == {"accepted": 1, "duplicates": 1, "rejected": len(invalid)}
    assert db.apple_health_count(42) == 1
    assert import_phone(db, 42, _page(None)) == {"accepted": 0, "duplicates": 0, "rejected": 1}


@pytest.mark.parametrize("data", [
    None, [], {}, {"workouts": []}, _page(schema=[]), _page(schema="open-health-export/v2"),
    _page(workouts="invalid"), _page(workouts=[_run()] * 5001),
])
def test_reject_bad_batches_before_writing(db, data):
    with pytest.raises(ValueError):
        import_phone(db, 42, data)
    assert not db.apple_health_count(42)


def test_probes_empty_pages_and_replay_batches(db):
    for page in (_page(test=True), _page(_run(), test=True), _page(metrics=[{"name": "steps"}])):
        assert import_phone(db, 42, page) == {"accepted": 0, "duplicates": 0, "rejected": 0}
    assert not db.apple_health_count(42)
    result = import_phone(db, 42, _page(workouts=[_run()] * 5000))
    assert result == {"accepted": 1, "duplicates": 4999, "rejected": 0}


def test_routes_upgrade_without_losing_history_or_leaking_between_profiles(db):
    second = {"t": "2024-08-02T22:45:31Z", "lat": -34.123, "lon": 138.123}
    early = dict(POINT, t="2024-08-03T08:15:01+09:30", note="private")
    initial = _page(_run(route=[second, early]))
    assert import_phone(db, 42, initial) == {
        "accepted": 1, "duplicates": 0, "rejected": 0, "routes": 1,
    }
    assert import_phone(db, 42, initial)["routes"] == 0
    assert import_phone(db, 99, initial)["routes"] == 1
    workout, = _apple(db)
    route_id = workout["route_id"]
    assert re.fullmatch("[0-9a-f]{32}", route_id) and workout["has_route"]
    assert "lat" not in json.dumps(workout) and "lon" not in json.dumps(workout)
    assert _apple(db, 99)[0]["route_id"] != route_id
    assert get_route(db, 42, route_id) == [POINT, second]
    assert get_route(db, 99, route_id) is None
    for invalid in ("", "f" * 32, None, [], {}, route_id + "/"):
        assert get_route(db, 42, invalid) is None

    extra = dict(POINT, lat=-34.13)  # Several points may share one rounded second.
    better = [POINT, extra, second]
    assert import_phone(db, 42, _page(_run(route=better)))["routes"] == 1
    assert _apple(db)[0]["route_id"] == route_id
    assert get_route(db, 42, route_id) == better
    better[-1] = dict(second, alt=0)
    assert import_phone(db, 42, _page(_run(route=better)))["routes"] == 1
    for worse in ([POINT], [POINT] * 5, [second] * 5, better):
        assert import_phone(db, 42, _page(_run(route=worse)))["routes"] == 0
    assert import_phone(db, 42, _page(_run()))["duplicates"] == 1
    assert get_route(db, 42, route_id) == better
    with db._conn() as conn:
        blob = conn.execute("SELECT points_zlib FROM apple_health_route WHERE user_id=42").fetchone()[0]
        assert json.loads(zlib.decompress(blob)) == better
        conn.execute("DELETE FROM apple_health_workout WHERE user_id=42")
        assert not conn.execute("SELECT 1 FROM apple_health_phone_id WHERE user_id=42").fetchone()
    assert get_route(db, 42, route_id) is None
    assert get_route(db, 99, _apple(db, 99)[0]["route_id"]) == [POINT, second]


def test_route_retry_repairs_only_unreadable_payloads_and_preserves_the_url(db):
    original = _page(_run(route=[POINT]))
    assert import_phone(db, 42, original)["routes"] == 1
    route_id = _apple(db)[0]["route_id"]
    # A changed, equally detailed route cannot displace a healthy track.
    other = _page(_run(route=[dict(POINT, lon=127)]))
    assert import_phone(db, 42, other)["routes"] == 0
    assert get_route(db, 42, route_id) == [POINT]
    for damaged in (b"truncated", zlib.compress(b"[]")):
        with db._conn() as conn:
            conn.execute("UPDATE apple_health_route SET points_zlib=?", (damaged,))
        assert get_route(db, 42, route_id) is None
        assert import_phone(db, 42, original)["routes"] == 1
        assert get_route(db, 42, route_id) == [POINT]
        assert import_phone(db, 42, original)["routes"] == 0


def test_reject_invalid_routes_without_partial_tracks(db):
    invalid = [
        None, [], {}, dict(POINT, lat=True), dict(POINT, lat=90.01), dict(POINT, lon=-180.1),
        dict(POINT, lat=float("nan")), dict(POINT, lon=[]), dict(POINT, alt=float("inf")),
        dict(POINT, alt=-12_001), dict(POINT, t=[]), dict(POINT, t="2024-08-02T22:45:02"),
        dict(POINT, t="2024-08-02T22:39:59Z"), dict(POINT, t="2024-08-02T23:50:01Z"),
    ]
    batch = [_run(route=[POINT, point]) for point in invalid]
    batch.extend((_run(route={"private": 1}), _run(route=[POINT] * 100_001)))
    assert import_phone(db, 42, _page(*batch)) == {
        "accepted": 1, "duplicates": len(batch) - 1, "rejected": 0, "routes": 0,
        "rejected_routes": len(batch),
    }
    assert "route_id" not in _apple(db)[0]
    assert import_phone(db, 42, _page(_run(route=[]))) == {
        "accepted": 0, "duplicates": 1, "rejected": 0,
    }


def test_invalid_route_keeps_summary_and_corrected_replay_adds_track(db):
    bad = _run(route=[POINT, {"lat": []}], activeKcal=175.1)
    assert import_phone(db, 42, _page(bad)) == {
        "accepted": 1, "duplicates": 0, "rejected": 0, "routes": 0, "rejected_routes": 1,
    }
    assert _apple(db)[0]["active_kcal"] == 175.1 and not _apple(db)[0]["has_route"]
    assert import_phone(db, 42, _page(_run(route=[POINT]))) == {
        "accepted": 0, "duplicates": 1, "rejected": 0, "routes": 1,
    }
    key = _apple(db)[0]["route_id"]
    assert import_phone(db, 42, _page(bad))["rejected_routes"] == 1
    assert get_route(db, 42, key) == [POINT]


def test_batch_size_is_bounded_and_unreadable_route_is_not_returned(db):
    huge = _run(route=[POINT] * 100_000)
    with pytest.raises(ValueError, match="500,000"):
        import_phone(db, 42, _page(_run(), *[huge] * 6))
    assert not db.apple_health_count(42)
    assert import_phone(db, 42, _page(huge))["routes"] == 1
    route_id = _apple(db)[0]["route_id"]
    assert len(get_route(db, 42, route_id)) == 100_000
    with db._conn() as conn:
        conn.execute("UPDATE apple_health_route SET points_zlib=?", (b"truncated",))
    assert get_route(db, 42, route_id) is None
