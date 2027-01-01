"""Bounded numeric summaries of Hevy imports. No network access or raw sets."""

import logging
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS hevy_workout_stats (
    user_id INTEGER NOT NULL,
    workout_id TEXT NOT NULL,
    set_count INTEGER,
    total_reps INTEGER,
    duration_seconds INTEGER,
    exercise_count INTEGER,
    volume_kg REAL,
    volume_partial INTEGER,
    best_rpe REAL,
    distance_m REAL,
    warmup_set_count INTEGER,
    PRIMARY KEY (user_id, workout_id),
    FOREIGN KEY (user_id, workout_id) REFERENCES hevy_imported(user_id, workout_id) ON DELETE CASCADE
);
"""

# A later edit is private unless the updated workout was also shared.
SHARED_WORKOUT = """
    p.kind='workout' AND p.status='sent' AND p.user_id=h.user_id
    AND p.workout_id=h.workout_id
    AND (h.updated_at IS NULL OR julianday(h.updated_at) <= julianday(p.at))
"""

_LIMIT = 200
_FIELDS = ("set_count", "total_reps", "duration_seconds", "exercise_count",
           "volume_kg", "best_rpe", "distance_m", "warmup_set_count")


def _value(key, value):
    if type(value) not in (int, float) or not 0 <= value <= 10**12:
        return None
    if key == "best_rpe":
        return value if value <= 10 else None
    if key in ("volume_kg", "distance_m"):
        return value
    return value if type(value) is int else None


def _lookup(conn, uid, wid):
    # A missing row means the workout is ineligible. A row of NULLs means
    # it is eligible but has no cached totals yet.
    return conn.execute(f"""
        SELECT s.set_count, s.total_reps, s.duration_seconds, s.exercise_count,
               s.volume_kg, s.best_rpe, s.distance_m, s.warmup_set_count, s.volume_partial
        FROM hevy_imported h JOIN hevy_account a USING (user_id)
        LEFT JOIN hevy_workout_stats s USING (user_id, workout_id)
        WHERE h.user_id=? AND h.workout_id=? AND h.retracted_at IS NULL AND (
            CAST(h.user_id AS TEXT)=(SELECT value FROM app_meta WHERE key='personal_owner_v1')
            OR EXISTS (SELECT 1 FROM hevy_feed_post p WHERE {SHARED_WORKOUT})
        )
    """, (uid, wid)).fetchone()


def record(db, uid: int, wid: str, summary: dict) -> bool:
    """Cache a current summary without changing the import or feed on failure."""
    try:
        if not wid or not isinstance(summary, dict) or summary.get("id", wid) != wid:
            return False
        values = tuple(_value(k, summary.get(k)) for k in _FIELDS)
        if all(v is None for v in values):
            return False
        values += (int(summary.get("volume_source") == "partial"),)
        with db._conn() as conn:
            previous = _lookup(conn, uid, wid)
            if previous is None or tuple(previous) == values:
                return False
            conn.execute("""
                INSERT OR REPLACE INTO hevy_workout_stats
                (user_id, workout_id, set_count, total_reps, duration_seconds, exercise_count,
                 volume_kg, best_rpe, distance_m, warmup_set_count, volume_partial)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (uid, wid, *values))
            conn.execute("""
                DELETE FROM hevy_workout_stats WHERE user_id=? AND workout_id IN (
                    SELECT s.workout_id FROM hevy_workout_stats s
                    JOIN hevy_imported h USING (user_id, workout_id)
                    WHERE s.user_id=? ORDER BY h.imported_at DESC, h.rowid DESC LIMIT -1 OFFSET ?
                )
            """, (uid, uid, _LIMIT))
            return True
    except sqlite3.Error:
        # The worker can run against an older database before migration.
        return False
    except Exception:  # noqa: BLE001 - cache failures must never interrupt a poll
        logging.getLogger(__name__).warning("Hevy summary cache unavailable.")
        return False


def read(conn, uid: int, wid: str) -> dict | None:
    """Use the caller's existing dashboard snapshot."""
    try:
        row = _lookup(conn, uid, wid)
    except sqlite3.OperationalError:
        return None
    if row is None or all(value is None for value in row[:-1]):
        return None
    stats = dict(zip(_FIELDS, row[:-1], strict=True))
    if row[-1]:
        stats["volume_source"] = "partial"
    return stats
