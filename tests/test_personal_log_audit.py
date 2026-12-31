"""Audit only a synthetic owner's logs. Raw personal values must stay private."""

import json
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from app import personal, personal_health
from app.db import Database
from app.personal_log_audit import audit

TZ = ZoneInfo("Australia/Adelaide")
OWNER, OTHER = 1234567, 7654321
START = datetime(2024, 6, 1, 15, 30, tzinfo=UTC)  # June 2, 01:00 locally.
PRIVATE = "private label"


@pytest.fixture
def db(tmp_path):
    with closing(Database(tmp_path / "journal.sqlite3")) as database:
        yield database


def _report(db, data=None):
    if data is None:
        data = personal.summary(db, OWNER, TZ)
    before = deepcopy(data)
    writes = db._connection.total_changes
    rows = audit(db, OWNER, TZ, data)
    assert db._connection.total_changes == writes and data == before
    assert all(set(row) == {"label", "count", "detail", "review"} for row in rows)
    text = json.dumps(rows).casefold()
    for sensitive in (PRIVATE, str(OWNER), str(OTHER), "77.321", "12.345", "489.7"):
        assert sensitive not in text
    return {r["label"]: r for r in rows}


def _phone(db, uid, *offsets):
    readings = [{"id": str(UUID(int=n)), "qty": 77.321, "source": PRIVATE,
                 "date": (START + timedelta(seconds=offset)).isoformat()}
                for n, offset in enumerate(offsets, 1)]
    personal_health.ingest(db, uid, {
        "schema": "open-health-export/v1",
        "metrics": [{"name": "weight_body_mass", "units": "kg", "data": readings}],
    })


def test_empty_owner_does_not_see_another_profiles_records(db):
    db.set_bodyweight(0, OTHER, 77.321, recorded_at=START)
    db.add_body_metrics(0, OTHER, {"body_fat_pct": (12.345, "%")}, recorded_at=START)
    db.calorie_add(0, OTHER, PRIVATE, 489.7, note=PRIVATE, logged_at=START)
    _phone(db, OTHER, 0, 2000)
    report = _report(db)
    assert len(report) == 4
    assert all(row["count"] == 0 and not row["review"] for row in report.values())


def test_weigh_in_sessions_and_unlinked_composition_hidden_from_normal_history(db):
    for offset in (0, 0, 45, 1800, 4 * 86400):
        db.set_bodyweight(0, OWNER, 77.321, recorded_at=START + timedelta(seconds=offset))
    db.add_body_metrics(0, OWNER, {"body_fat_pct": (12.345, "%"), "bmi": (20, "")},
                        recorded_at=START)
    db.add_body_metrics(0, OWNER, {"body_fat_pct": (12.345, "%")},
                        recorded_at=START + timedelta(seconds=45))
    missing = START + timedelta(hours=4)
    db.set_bodyweight(0, OTHER, 77.321, recorded_at=missing)
    with db._conn() as conn:
        conn.execute("""
            INSERT INTO body_metrics (user_id, guild_id, metric, value, recorded_at)
            VALUES (?, 0, ?, ?, ?)
        """, (OWNER, PRIVATE, 12.345, missing.isoformat()))
    result = _report(db)
    weight = result["Saved weigh-ins"]
    assert weight["count"] == 5 and len(weight["review"]) == 3
    assert "2024-06-02 to 2024-06-06" in weight["detail"] and "3 days" in weight["detail"]
    assert any("01:00:00" in item and "same time · same weight" in item for item in weight["review"])
    assert any("45 seconds apart · same weight" in item for item in weight["review"])
    assert any("1755 seconds apart" in item for item in weight["review"])
    composition = result["Body composition"]
    assert composition["count"] == 4 and len(composition["review"]) == 2
    assert any("05:00:00" in item and "no saved" in item for item in composition["review"])
    assert any("one minute" in item for item in composition["review"])


def test_saved_weigh_ins_compare_values_privately_and_show_fractional_seconds(db):
    db.set_bodyweight(0, OWNER, 77.321, recorded_at=START)
    db.set_bodyweight(0, OWNER, 77.322, recorded_at=START + timedelta(milliseconds=375))
    db.set_bodyweight(0, OWNER, 77.322, recorded_at=START + timedelta(seconds=1800, milliseconds=375))
    db.set_bodyweight(0, OWNER, 77.322, recorded_at=START + timedelta(seconds=3600, milliseconds=376))
    items = _report(db)["Saved weigh-ins"]["review"]
    assert len(items) == 2
    assert "0.375 seconds apart · different weights" in items[1]
    assert "1800 seconds apart · same weight" in items[0]
    assert "77.322" not in str(items)


def test_phone_scale_overlap_ties_and_repeated_readings_are_expected(db):
    db.set_bodyweight(0, OWNER, 77.321, recorded_at=START)
    _phone(db, OWNER, -1801, -1800, 0, 1800, 1801, 1801, 1830)
    data = personal.summary(db, OWNER, TZ)
    assert len(data["weights"]) == 3
    result = _report(db, data)
    assert result["Saved weigh-ins"]["count"] == 1
    phone = result["Phone weights"]
    assert phone["count"] == 7 and phone["review"] == []
    assert "2 phone-only sessions · 3 matched saved weigh-ins · 2 grouped" in phone["detail"]
    data["weights"][0]["weight_kg"] += 1
    issues = _report(db, data)["Phone weights"]["review"]
    assert len(issues) == 1 and "differs" in issues[0]
    # A stale view without one of the two expected phone sessions is reviewable.
    data["weights"] = data["weights"][1:]
    issues = _report(db, data)["Phone weights"]["review"]
    assert len(issues) == 1 and "missing" in issues[0]


def test_an_undated_orphan_does_not_hide_other_checks(db):
    with db._conn() as conn:
        conn.execute("""
            INSERT INTO body_metrics (user_id, guild_id, metric, value, recorded_at)
            VALUES (?, 0, ?, ?, ?)
        """, (OWNER, PRIVATE, 12.345, PRIVATE))
    result = _report(db)["Body composition"]
    assert result["count"] == 1 and "1 unlinked reading" in result["detail"]
    assert len(result["review"]) == 1 and "Undated" in result["review"][0]


def test_nutrition_checks_meal_pairs_and_matches_notes_without_displaying_them(db):
    for source, seconds, note in [(1, 0, PRIVATE), (2, 0, PRIVATE), (3, 35, "PRIVATE   LABEL"),
                                  (4, 35, "Different food"), (5, 259200, PRIVATE)]:
        when = START + timedelta(seconds=seconds)
        db.calorie_add(0, OWNER, PRIVATE, 489.7, note=note, logged_at=when, message_id=source)
        db.protein_add(0, OWNER, PRIVATE, 20, note=note, logged_at=when, message_id=source)
    # Unpaired single macros are legitimate, even with the same timestamp.
    db.calorie_add(0, OWNER, PRIVATE, 489.7, logged_at=START)
    db.protein_add(0, OWNER, PRIVATE, 20, logged_at=START)
    report = _report(db)["Nutrition"]
    assert report["count"] == 7 and len(report["review"]) == 2
    assert any("same time" in item for item in report["review"])
    assert any("one minute" in item for item in report["review"])
    assert "2 days" in report["detail"]


def test_nutrition_inconsistent_links_are_owner_scoped(db):
    for source in (1, 2, 3):
        db.calorie_add(0, OWNER, PRIVATE, 80 * source, note=PRIVATE, logged_at=START, message_id=source)
    db.protein_add(0, OWNER, PRIVATE, 20, note="Different", logged_at=START, message_id=1)
    db.protein_add(0, OWNER, PRIVATE, 30, note=PRIVATE, logged_at=START + timedelta(hours=1), message_id=2)
    db.protein_add(0, OTHER, PRIVATE, 20, note="Other", logged_at=START, message_id=3)
    result = _report(db)["Nutrition"]
    assert result["count"] == 4 and len(result["review"]) == 2
    assert any("labels" in item for item in result["review"])
    assert any("timestamps" in item for item in result["review"])


def test_paired_macros_allow_brief_delays_only_on_the_same_local_date(db):
    midnight = START - timedelta(hours=1)
    # Independent timestamps from older clients can be in either order.
    for source, when, offset in [(1, START, 0.001), (2, START, -60), (3, START, 60),
                                 (4, START, 60.001), (5, midnight, -0.001), (6, START, 0)]:
        db.calorie_add(0, OWNER, PRIVATE, 80 * source, note=PRIVATE, logged_at=when, message_id=source)
        db.protein_add(0, OWNER, PRIVATE, 20, note=PRIVATE,
                       logged_at=when + timedelta(seconds=offset), message_id=source)
    report = _report(db)["Nutrition"]
    assert report["count"] == 6 and len(report["review"]) == 2
    assert "3 pairs saved up to 60 seconds apart on the same day" in report["detail"]
    assert "more than 60 seconds" in report["review"][0]
    assert "00:00:00" in report["review"][1] and "different local dates" in report["review"][1]


def test_repeated_local_time_during_dst_is_not_a_duplicate(db):
    for zone in ("+10:30", "+09:30"):
        stamp = datetime.fromisoformat("2024-04-07T02:15:00" + zone)
        db.set_bodyweight(0, OWNER, 77.321, recorded_at=stamp)
        db.calorie_add(0, OWNER, PRIVATE, 489.7, note=PRIVATE, logged_at=stamp)
    assert all(not row["review"] for row in _report(db).values())
