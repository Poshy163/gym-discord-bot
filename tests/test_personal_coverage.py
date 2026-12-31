"""Stored coverage must depend on actual rows, including after large deletions."""

from contextlib import closing
from datetime import UTC

from app.db import Database
from app.personal_coverage import inventory


def test_coverage_skips_empty_rowid_ranges_and_counts_each_owner_row_once():
    with closing(Database(":memory:")) as db:
        statements = []
        with db._conn() as conn:
            conn.executemany("""
                INSERT INTO phone_health_sample
                    (rowid, user_id, sample_id, kind, started, anchor, quantity, source)
                VALUES (?, ?, ?, 'step_count', ?, 0, 1, 'Watch')
            """, [(1, 42, b"a", 0), (20_000, 42, b"b", 86_400), (20_001, 42, b"c", 172_800),
                  (10_000_000, 42, b"d", 259_200), (20_000_000, 99, b"e", 345_600)])
            conn.set_trace_callback(statements.append)
        report = inventory(db, 42, UTC)
        assert report["samples"] == 4
        assert next(r for r in report["series"] if r["label"] == "Steps") == {
            "label": "Steps", "count": 4, "first": "1970-01-01", "last": "1970-01-04",
        }
        assert sum("phone_health_sample" in sql for sql in statements) < 20
