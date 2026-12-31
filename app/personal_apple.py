"""Owner-bound Actually Free Health Data workouts and optional GPS routes."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from math import isclose
from uuid import UUID

from . import apple_health, personal_routes
from .db import Database
from .personal_routes import get_route
from .personal_workouts import _sport

__all__ = ["get_route", "import_phone", "merge_recordings"]

MAX_WORKOUTS = 5_000
SCHEMA = "open-health-export/v1"


def _measurement(item, key, maximum, *, required=False):
    value = item.get(key)
    if value is None and not required:
        return None
    if type(value) not in (float, int) or not 0 <= value <= maximum:
        raise ValueError("Invalid workout measurement.")
    return value


def _workout(item: object, now: datetime) -> dict:
    if not isinstance(item, dict):
        raise apple_health.WorkoutValidationError("Invalid workout.")

    raw_id = item.get("id")
    if not isinstance(raw_id, str) or len(raw_id) not in (32, 36, 38):
        raise ValueError("Invalid HealthKit identifier.")
    identifier = str(UUID(raw_id))

    # Allowlist only workout fields. The Shortcut parser hashes 'apple:<id>',
    # so canonical uppercase UUIDs also match earlier iPhone submissions.
    fields = {"id": identifier.upper()}
    for key in ("type", "start", "end", "source"):
        text = item.get(key)
        if key == "source" and text is None:
            continue
        if not isinstance(text, str) or len(text) > 100 or "\0" in text:
            raise ValueError("Invalid workout text.")
        text.encode("utf-8")  # Reject isolated surrogates before SQLite.
        fields[key if key != "source" else "source_name"] = text
    distance = _measurement(item, "distanceKm", 10_000)
    fields["distance_m"] = round(distance * 1000, 6) if distance is not None else None
    fields["active_kcal"] = _measurement(item, "activeKcal", 100_000)
    fields["avg_heart_rate"] = _measurement(item, "avgHr", 300)
    peak = _measurement(item, "maxHr", 300)

    # Active time excludes pauses. The exporter rounds minutes to hundredths
    # and independently encodes both timestamps to whole seconds.
    workout = apple_health.parse_workout(fields, now=now)
    duration = _measurement(item, "durationMin", apple_health.MAX_WORKOUT_SECONDS / 60,
                            required=True) * 60
    elapsed = (workout.ended_at - workout.started_at).total_seconds()
    if (workout.started_at.year < 1900 or workout.ended_at > now
            or duration <= 0 or duration > elapsed + 1.3):
        raise ValueError("Invalid workout interval.")

    start = workout.started_at.replace(microsecond=0)
    end = workout.ended_at.replace(microsecond=0)
    return {
        "healthkit_hash": workout.workout_id,
        "legacy_hash": hashlib.sha256(f"apple:{identifier}".encode()).hexdigest(),
        "activity": workout.activity,
        "started_at": workout.started_at.isoformat(),
        "ended_at": workout.ended_at.isoformat(),
        "duration_s": max(1, int(min(duration, elapsed) + 0.5)),
        "active_kcal": workout.active_kcal,
        "distance_m": workout.distance_m,
        "avg_heart_rate": workout.avg_heart_rate,
        "max_heart_rate": peak,
        "source_name": workout.source_name,
        "received_at": now.isoformat(),
        "start": start.isoformat(),
        "next_start": (start + timedelta(seconds=1)).isoformat(),
        "end": end.isoformat(),
        "next_end": (end + timedelta(seconds=1)).isoformat(),
    }


def _activity_key(activity):
    # Shortcuts often add Indoor/Outdoor. XML uses HealthKit's long names
    # where the exporter uses the shorter names shown in Fitness.
    name = "".join(ch for ch in activity.casefold() if ch.isalnum())
    name = name.removeprefix("hkworkoutactivitytype").removeprefix("indoor").removeprefix("outdoor")
    return {
        "highintensityintervaltraining": "hiit", "strengthtraining": "strength",
        "swimbikerun": "multisport", "skatingsports": "skating", "surfingsports": "surfing",
        "wheelchairrunpace": "wheelchairrun", "wheelchairwalkpace": "wheelchairwalk",
    }.get(name, _sport(name))


def _same_recording(a, b):
    """Check independently rounded summaries when the end timestamps differ.

    Exact device and start second plus active duration, distance and energy
    distinguish a paused workout from another activity near the same time.
    """
    return bool(
        a["started_at"][:19] == b["started_at"][:19]
        and a["source_name"] and a["source_name"] == b["source_name"]
        and _activity_key(a["activity"]) == _activity_key(b["activity"])
        and abs(a["duration_s"] - b["duration_s"]) <= 1
        and a["distance_m"] and b["distance_m"]
        and abs(a["distance_m"] - b["distance_m"]) <= 5.01
        and a["active_kcal"] and b["active_kcal"]
        # Ignore binary subtraction noise at the inclusive tenth-kcal boundary.
        and round(abs(a["active_kcal"] - b["active_kcal"]), 9) <= 0.1
    )


def _conflicting_measurements(a, b):
    # Only override a time match when both positive measurements differ by
    # more than a factor of two and exceed the floors for short recordings.
    return all(
        a[key] and b[key] and not isclose(a[key], b[key], rel_tol=0.5, abs_tol=floor)
        for key, floor in (("distance_m", 100), ("active_kcal", 10))
    )


def merge_recordings(rows):
    """Combine earlier double imports for display without deleting source data."""
    by_start = defaultdict(list)
    for i, row in enumerate(rows):
        by_start[row["started_at"][:19]].append(i)
    hidden = set()
    for group in by_start.values():
        if len(group) != 2:
            continue
        i, j = group
        if not _same_recording(rows[i], rows[j]):
            continue
        # The original summary comes first at an identical start. Keep its
        # measurements and add heart metrics and GPS from the other record.
        for key in ("avg_heart_rate", "max_heart_rate", "route_id"):
            if rows[i].get(key) is None and rows[j].get(key) is not None:
                rows[i][key] = rows[j][key]
        rows[i]["has_route"] = "route_id" in rows[i]
        hidden.add(j)
    return [row for i, row in enumerate(rows) if i not in hidden]


def _existing(conn, row):
    # UUID is stable across retries and label changes. Older Shortcut IDs
    # hashed the exact spelling of the supplied UUID, including its case.
    existing = conn.execute("""
        SELECT workout_id, started_at, ended_at, activity, source_name,
               duration_s, distance_m, active_kcal FROM apple_health_workout
        WHERE user_id=:owner AND workout_id IN (
            (SELECT workout_id FROM apple_health_phone_id
             WHERE user_id=:owner AND healthkit_hash=:healthkit_hash),
            :healthkit_hash, :legacy_hash
        ) LIMIT 1
    """, row).fetchone()
    if existing:
        return existing
    # Legacy XML and many Shortcuts had no stable UUID. Compare both UTC
    # seconds and sport so unrelated recordings don't share metrics or GPS.
    candidates = conn.execute("""
        SELECT workout_id, started_at, ended_at, activity, source_name,
               duration_s, distance_m, active_kcal, EXISTS (
            SELECT 1 FROM apple_health_phone_id p
            WHERE p.user_id=w.user_id AND p.workout_id=w.workout_id
        ) AS linked FROM apple_health_workout w
        WHERE user_id=:owner AND started_at >= :start AND started_at < :next_start
        ORDER BY received_at, workout_id
    """, row)
    sport = _activity_key(row["activity"])
    generic = []
    rounded = []
    for candidate in candidates:
        if not row["end"] <= candidate["ended_at"] < row["next_end"]:
            if _same_recording(candidate, row):
                rounded.append(candidate)
            continue
        if _conflicting_measurements(candidate, row):
            continue
        other = _activity_key(candidate["activity"])
        if other == sport:
            return candidate
        if not candidate["linked"] and other in ("workout", "exercise", "other"):
            generic.append(candidate)
    if len(rounded) == 1:
        return rounded[0]
    return generic[0] if len(generic) == 1 else None


def _store(conn, row, route) -> tuple[bool, bool]:
    existing = _existing(conn, row)
    if existing:
        # A UUID replay with unrelated dates must not attach another route.
        for key in ("started_at", "ended_at"):
            delta = datetime.fromisoformat(row[key]) - datetime.fromisoformat(existing[key])
            if abs(delta.total_seconds()) > 1 and not _same_recording(row, existing):
                return False, False
        row["workout_id"] = existing["workout_id"]
        conn.execute("""
            UPDATE apple_health_workout SET
                active_kcal=coalesce(active_kcal, :active_kcal),
                distance_m=coalesce(distance_m, :distance_m),
                avg_heart_rate=coalesce(avg_heart_rate, :avg_heart_rate),
                source_name=coalesce(source_name, :source_name)
            WHERE user_id=:owner AND workout_id=:workout_id
        """, row)
    else:
        row["workout_id"] = row["healthkit_hash"]
        conn.execute("""
            INSERT INTO apple_health_workout
                (user_id, workout_id, activity, started_at, ended_at, duration_s,
                 active_kcal, distance_m, avg_heart_rate, source_name, received_at)
            VALUES (:owner, :workout_id, :activity, :started_at, :ended_at, :duration_s,
                    :active_kcal, :distance_m, :avg_heart_rate, :source_name, :received_at)
        """, row)
    conn.execute("""
        INSERT INTO apple_health_phone_id (user_id, healthkit_hash, workout_id, max_heart_rate)
        VALUES (:owner, :healthkit_hash, :workout_id, :max_heart_rate)
        ON CONFLICT(user_id, healthkit_hash) DO UPDATE SET max_heart_rate=excluded.max_heart_rate
        WHERE apple_health_phone_id.max_heart_rate IS NULL AND excluded.max_heart_rate IS NOT NULL
    """, row)
    saved = route is not None and personal_routes.save(conn, row["owner"], row["workout_id"], route)
    return existing is None, saved


def import_phone(db: Database, uid: int, body: dict) -> dict:
    """Import one page. Other HealthKit types and device deletions are not workouts."""
    if not isinstance(body, dict) or body.get("schema") != SCHEMA:
        raise ValueError(f"Expected an Actually Free Health Data {SCHEMA} file.")
    if body.get("test") is True:
        return {"accepted": 0, "duplicates": 0, "rejected": 0}
    items = body.get("workouts")
    if not isinstance(items, list) or len(items) > MAX_WORKOUTS:
        raise ValueError(f"Expected an array of up to {MAX_WORKOUTS} workouts.")
    points = sum(len(item["route"]) for item in items
                 if isinstance(item, dict) and isinstance(item.get("route"), list)
                 and len(item["route"]) <= personal_routes.MAX_POINTS)
    if points > personal_routes.MAX_BATCH_POINTS:
        raise ValueError("Send at most 500,000 GPS points per batch. Try a shorter history range.")

    now = datetime.now(UTC)
    rows = []
    rejected_routes = 0
    for item in items:
        try:
            row = _workout(item, now)
        except (ValueError, OverflowError):
            continue
        # Invalid GPS should not discard a valid workout or replace a
        # previous good route. Never keep only part of a malformed track.
        route = None
        track = item.get("route")
        if track is not None and not isinstance(track, list):
            rejected_routes += 1
        elif track:
            try:
                route = personal_routes.encode(track, row["started_at"], row["ended_at"])
            except (ValueError, OverflowError):
                rejected_routes += 1
        rows.append(({"owner": uid, **row}, route))

    accepted = 0
    routes = set()
    if rows:
        with db._conn() as conn:
            for row, route in rows:
                created, saved = _store(conn, row, route)
                accepted += created
                if saved:
                    routes.add(row["workout_id"])
    result = {
        "accepted": accepted,
        "duplicates": len(rows) - accepted,
        "rejected": len(items) - len(rows),
    }
    if points or rejected_routes:
        result["routes"] = len(routes)
    if rejected_routes:
        result["rejected_routes"] = rejected_routes
    return result
