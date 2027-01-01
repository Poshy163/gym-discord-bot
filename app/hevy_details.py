"""Private, ordered set history for the journal owner, independent of the feed."""

import json
import logging
import math
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS hevy_workout_details (
    user_id INTEGER NOT NULL REFERENCES hevy_account(user_id) ON DELETE CASCADE,
    workout_id TEXT NOT NULL,
    updated_at TEXT,
    duration_s INTEGER,
    set_count INTEGER,
    payload TEXT,
    retry_after INTEGER,
    PRIMARY KEY (user_id, workout_id),
    FOREIGN KEY (user_id, workout_id) REFERENCES hevy_imported(user_id, workout_id) ON DELETE CASCADE
);
"""

# Install after the migration adding updated_at and retracted_at on older ledgers.
INVALIDATE = """
CREATE TRIGGER IF NOT EXISTS discard_hevy_details
AFTER UPDATE OF updated_at, retracted_at ON hevy_imported
WHEN NEW.retracted_at IS NOT NULL OR OLD.updated_at IS NOT NEW.updated_at
BEGIN
    DELETE FROM hevy_workout_details WHERE user_id=NEW.user_id AND workout_id=NEW.workout_id;
END
"""

_OWNER = """
    h.user_id=? AND h.retracted_at IS NULL
    AND CAST(h.user_id AS TEXT)=(SELECT value FROM app_meta WHERE key='personal_owner_v1')
"""
_CURRENT = """
    FROM hevy_imported h JOIN hevy_account a USING(user_id)
    LEFT JOIN hevy_workout_details d ON d.user_id=h.user_id AND d.workout_id=h.workout_id
        AND d.updated_at IS h.updated_at
"""


def _text(value, limit):
    if not isinstance(value, str):
        return None
    return value.strip()[:limit] or None


def _number(value, *, integer=False, maximum=10**9):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(n) or not 0 <= n <= maximum or (integer and not n.is_integer()):
        return None
    return int(n) if integer else n


def _set(row):
    return {
        "type": (_text(row.get("type"), 32) or "normal").lower(),
        "reps": _number(row.get("reps"), integer=True),
        "weight_kg": _number(row.get("weight_kg")),
        "rpe": _number(row.get("rpe"), maximum=10),
        "duration_seconds": _number(row.get("duration_seconds"), integer=True),
        "distance_meters": _number(row.get("distance_meters")),
        "custom_metric": _number(row.get("custom_metric")),
    }


def _project(workout, summary, templates):
    # The Discord summary omits unweighted and warm-up sets from set_details.
    # Preserve every logged set in order and keep only fields the journal uses.
    exercises = workout.get("exercises")
    if not isinstance(exercises, list) or len(exercises) > 250:
        return None
    out = []
    count = 0
    for ex, stats in zip(exercises, summary["exercises"], strict=True):
        sets = ex.get("sets")
        if not isinstance(sets, list) or len(sets) + count > 5000:
            return None  # Never save a partial session as complete.
        count += len(sets)
        template = (templates or {}).get(stats["template_id"]) or {}
        kind = _text(template.get("type") or ex.get("kind") or ex.get("type"), 64)
        superset = stats["superset_id"]
        out.append({
            "title": _text(stats["title"], 256) or "Exercise",
            "kind": kind.lower() if kind else ("bodyweight_assisted" if stats.get("assisted") else None),
            "is_custom": bool(template.get("is_custom") or ex.get("is_custom")),
            "load_title": _text(template.get("title"), 256),
            "notes": _text(stats["notes"], 4096),
            "rest_seconds": _number(stats["rest_seconds"], integer=True),
            "superset_id": (_number(superset, integer=True) if type(superset) is int
                            else _text(superset, 64)),
            "sets": [_set(row) for row in sets],
        })
    duration = _number(summary.get("duration_seconds"), integer=True)
    payload = {
        "duration_s": duration, "description": _text(summary.get("description"), 8192),
        "exercises": out,
    }
    if not workout.get("start_time"):
        # A creation timestamp can place an undated workout in history but
        # cannot determine which weigh-ins preceded it.
        payload["missing_start"] = True
    return payload, duration, count


def record(db, uid, wid, workout, summary, templates=None, *, stamp=None):
    """Capture a version already accepted by the lift importer. Never claim an import."""
    try:
        if not wid or str(workout.get("id") or "") != wid:
            return False
        stamp = stamp or workout.get("updated_at") or None
        with db._conn() as conn:
            row = conn.execute(f"""
                SELECT h.updated_at, h.lifts_linked, d.payload, d.set_count {_CURRENT}
                WHERE {_OWNER} AND h.workout_id=? AND
                      (h.updated_at IS ? OR julianday(h.updated_at)=julianday(?))
            """, (uid, wid, stamp, stamp)).fetchone()
            if row is None:
                return False
            projected = _project(workout, summary, templates)
            if projected is None:
                return False
            data, duration, count = projected
            if count < (row["lifts_linked"] or 0):
                return False  # An abbreviated listing cannot replace the full workout.
            if row["payload"] and (count < row["set_count"] or not templates):
                # A transient template lookup failure must not erase load types.
                return True
            # A normal poll may enrich a template. Keep a local confirmation
            # for this version only. INVALIDATE discards it on edits/deletions.
            if row["payload"]:
                try:
                    confirmed = json.loads(row["payload"]).get("confirmed_volume_kg")
                except (ValueError, AttributeError, RecursionError):
                    confirmed = None
                if _number(confirmed) is not None:
                    data["confirmed_volume_kg"] = confirmed
            payload = json.dumps(data, allow_nan=False, separators=(",", ":"))
            if payload != row["payload"]:
                conn.execute("""
                    INSERT OR REPLACE INTO hevy_workout_details
                        (user_id, workout_id, updated_at, duration_s, set_count, payload)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (uid, wid, row["updated_at"], duration, count, payload))
            return True
    except Exception as exc:  # noqa: BLE001 - optional detail must not interrupt sync or feed delivery
        logging.getLogger(__name__).warning("Could not store Hevy details (%s).", type(exc).__name__)
        return False


def read(conn, uid, wid):
    """Return only the current owner's details, never a different feed member's."""
    try:
        row = conn.execute(f"""
            SELECT d.payload {_CURRENT} WHERE {_OWNER} AND h.workout_id=?
        """, (uid, wid)).fetchone()
        if row and row[0]:
            data = json.loads(row[0])
            if isinstance(data, dict) and isinstance(data.get("exercises"), list):
                return data
    except (sqlite3.OperationalError, ValueError, RecursionError):
        pass  # The caller can use original lift rows on older installations.
    return None


def pending(db, uid, limit):
    """Prioritise untried imports. A NULL retry time on an empty row means 404."""
    with db._read_snapshot() as conn:
        return [row[0] for row in conn.execute(f"""
            SELECT h.workout_id {_CURRENT}
            WHERE {_OWNER} AND h.started_at IS NOT NULL AND d.payload IS NULL
              AND (d.user_id IS NULL OR d.retry_after<=?)
            ORDER BY d.retry_after, h.started_at DESC, h.rowid DESC LIMIT ?
        """, (uid, int(time.time()), limit))]


def defer(db, uid, wid, *, unavailable=False):
    """A missing remote detail must never remove the import or any local sets."""
    retry = None if unavailable else int(time.time()) + 3600
    with db._conn() as conn:
        conn.execute(f"""
            INSERT INTO hevy_workout_details (user_id, workout_id, updated_at, retry_after)
            SELECT h.user_id, h.workout_id, h.updated_at, ?
            FROM hevy_imported h JOIN hevy_account a USING(user_id)
            WHERE {_OWNER} AND h.workout_id=?
            ON CONFLICT(user_id, workout_id) DO UPDATE SET retry_after=excluded.retry_after
            WHERE payload IS NULL
        """, (retry, uid, wid))
