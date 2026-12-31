"""History integrity checks are read-only and scoped to one profile."""
from contextlib import closing
from datetime import UTC
from uuid import UUID
from zoneinfo import ZoneInfo

from app import personal_audit, personal_health
from app.db import Database


def _sample(n, date, qty=8, source="Example Watch", **fields):
    return dict(id=str(UUID(int=n)), date=date, source=source, qty=qty, **fields)


def _page(*entries, sleep=None):
    return {"schema": "open-health-export/v1", "sleep": sleep or [],
            "metrics": [{"name": "step_count", "units": "count", "data": list(entries)}]}


def test_matches_are_distinct_from_replay_and_independent_device_observations():
    with closing(Database(":memory:")) as db:
        stamp = "2024-02-28T17:00:00Z"
        # The same numbers with a different time interval are a different observation.
        page = _page(_sample(1, stamp), _sample(2, "2024-03-02T02:00:00Z", 0),
                     _sample(3, stamp, source="Phone"), _sample(4, stamp),
                     _sample(5, stamp, end="2024-02-28T17:01:00Z"), _sample(6, stamp, 10))
        personal_health.ingest(db, 4, page)
        personal_health.ingest(db, 4, page)
        personal_health.ingest(db, 7, _page(_sample(7, "2024-03-01T01:00:00Z")))
        report = personal_audit.sample_report(db, 4, ZoneInfo("Australia/Adelaide"))
        assert report["samples"] == 6 and report["duplicate_ids"] == 0
        row = next(r for r in report["series"] if r["label"] == "Steps")
        assert row == {"label": "Steps", "days": 2, "count": 6, "same": 1, "cross": 1,
                       "first": "2024-02-29", "last": "2024-03-02", "missing": 1,
                       "gaps": [["2024-03-01", "2024-03-01", 1]], "repeats": [["2024-02-29", 1]]}
        assert "Example Watch" not in str(report)
        assert personal_audit.sample_report(db, 4, ZoneInfo("Australia/Adelaide")) == report
        assert personal_audit.sample_report(db, 8, UTC)["samples"] == 0


def test_midnight_and_in_bed_only_nights_follow_the_daily_chart():
    def stage(i, day, name):
        return {"id": str(UUID(int=i)), "start": day + "T20:00:00Z",
                "end": day + "T22:00:00Z", "stage": name}

    with closing(Database(":memory:")) as db:
        page = _page(_sample(1, "2024-12-30T23:50:00Z", end="2024-12-31T00:05:00Z"),
                     _sample(2, "2025-01-01T19:00:00Z", end="2025-01-02T00:00:00Z"),
                     sleep=[stage(3, "2024-12-30", "core"), stage(4, "2024-12-31", "inBed"),
                            stage(5, "2025-01-01", "asleep")])
        personal_health.ingest(db, 1, page)
        report = personal_audit.sample_report(db, 1, UTC)
        items = {row["label"]: row for row in report["series"]}
        assert items["Sleep"]["missing"] == items["Steps"]["missing"] == 0
        assert items["Steps"]["days"] == 3 and items["Steps"]["count"] == 2
        assert items["Body weight"]["missing"] is None
        assert report["asleep_gaps"] == [["2025-01-01", "2025-01-01", 1]]
        assert report["asleep_days"] == 2
