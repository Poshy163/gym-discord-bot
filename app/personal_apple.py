"""Import only workout summaries extracted from a Health export in the browser."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from . import apple_health
from .db import Database


def _summary(item: object, now: datetime) -> dict:
    if not isinstance(item, dict):
        raise apple_health.WorkoutValidationError("Invalid workout.")

    # Pass only the journal's allowlist to the Shortcut parser. In particular
    # an export UUID, client-supplied user ID or token never determines identity.
    fields = {}
    for key in ("activity", "started_at", "ended_at", "source_name"):
        text = item.get(key)
        if key == "source_name" and text is None:
            continue
        if not isinstance(text, str) or len(text) > 100 or "\0" in text:
            raise ValueError("Invalid workout text.")
        text.encode("utf-8")  # Reject isolated surrogates before the SQLite batch.
        fields[key] = text
    for key in ("active_kcal", "distance_m", "avg_heart_rate", "duration_s"):
        value = item.get(key)
        if value is None and key != "duration_s":
            continue
        if (type(value) not in (float, int, str)
                or (isinstance(value, str) and not 1 <= len(value) <= 32)):
            raise ValueError("Invalid workout measurement.")
        fields[key] = float(value)

    # Export duration is active time. Long pauses are valid, so use the
    # existing parser to validate the wall-clock interval separately.
    duration = fields.pop("duration_s")
    workout = apple_health.parse_workout(fields, now=now)
    if (workout.started_at.year < 1900 or workout.ended_at > now
            or not 1 <= duration <= apple_health.MAX_WORKOUT_SECONDS
            or round(duration) > workout.duration_s):
        raise ValueError("Invalid workout interval.")

    start = workout.started_at.replace(microsecond=0)
    end = workout.ended_at.replace(microsecond=0)
    key = f"health-export:{start.isoformat()}|{end.isoformat()}"
    return {
        "workout_id": hashlib.sha256(key.encode()).hexdigest(),
        "activity": workout.activity,
        "started_at": workout.started_at.isoformat(),
        "ended_at": workout.ended_at.isoformat(),
        "duration_s": round(duration),
        "active_kcal": workout.active_kcal,
        "distance_m": workout.distance_m,
        "avg_heart_rate": workout.avg_heart_rate,
        "source_name": workout.source_name,
        "received_at": now.isoformat(),
        "start": start.isoformat(),
        "next_start": (start + timedelta(seconds=1)).isoformat(),
        "end": end.isoformat(),
        "next_end": (end + timedelta(seconds=1)).isoformat(),
    }


def import_workouts(db: Database, uid: int, body: dict) -> dict:
    """Add one owner-bound batch, leaving legacy workouts and account links intact."""
    items = body.get("workouts") if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= apple_health.MAX_BATCH_SIZE:
        raise ValueError(f"Send between 1 and {apple_health.MAX_BATCH_SIZE} workouts.")

    now = datetime.now(timezone.utc)
    rows = []
    for item in items:
        try:
            rows.append({"owner": uid, **_summary(item, now)})
        except (ValueError, OverflowError):
            continue

    # Earlier Shortcuts generated IDs from UUIDs or activity labels. Compare
    # both UTC seconds too, using the existing (user_id, started_at) index.
    # One transaction also covers duplicates within this batch. A manual
    # import must not update Shortcut tokens, last contact, or feed messages.
    accepted = 0
    if rows:
        with db._conn() as conn:
            accepted = conn.executemany(
                """INSERT INTO apple_health_workout
                   (user_id, workout_id, activity, started_at, ended_at, duration_s,
                    active_kcal, distance_m, avg_heart_rate, source_name, received_at)
                   SELECT :owner, :workout_id, :activity, :started_at, :ended_at, :duration_s,
                          :active_kcal, :distance_m, :avg_heart_rate, :source_name, :received_at
                   WHERE NOT EXISTS (
                       SELECT 1 FROM apple_health_workout WHERE user_id = :owner
                       AND started_at >= :start AND started_at < :next_start
                       AND ended_at >= :end AND ended_at < :next_end
                   )
                   ON CONFLICT(user_id, workout_id) DO NOTHING""",
                rows,
            ).rowcount
    return {
        "accepted": accepted,
        "duplicates": len(rows) - accepted,
        "rejected": len(items) - len(rows),
    }
