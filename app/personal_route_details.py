"""Read-only workout summaries and independent observations in a route's time window."""

import re
from datetime import UTC, datetime

from .apple_health import MAX_WORKOUT_SECONDS
from .db import Database

_CHART_LIMIT = 8192
_SOURCES = ("Apple Watch", "iPhone", "Apple Health", "Hevy", "Strava", "Garmin", "Fitbit", "Polar", "Watch")


def _heart_rate(conn, uid, start, end):
    # Heart rate uses its start as the indexed anchor. The samples have no
    # workout key, so they describe the time window, including any pauses.
    rows = conn.execute("""
        SELECT anchor, quantity FROM phone_health_sample
        WHERE user_id=? AND anchor BETWEEN ? AND ? AND kind='heart_rate'
              AND quantity > 0 AND quantity <= 500
        ORDER BY anchor, quantity
    """, (uid, start, end))
    samples, buckets = [], {}
    previous = low = high = None
    count = total = 0
    slots = _CHART_LIMIT // 2 - 1
    for stamp, bpm in rows:
        point = (stamp, bpm)
        # Independent devices or re-exports can report an identical reading.
        if point == previous:
            continue
        previous = point
        count += 1
        total += bpm
        low = bpm if low is None else min(low, bpm)
        high = bpm if high is None else max(high, bpm)
        if count <= _CHART_LIMIT:
            samples.append(point)
        # Keep actual peaks and troughs in each time interval if the series
        # outgrows the chart. Statistics still cover every unique observation.
        index = min(slots - 1, int(slots * (stamp - start) / (end - start)))
        extremes = buckets.setdefault(index, [point, point])
        if bpm < extremes[0][1]:
            extremes[0] = point
        if bpm >= extremes[1][1]:
            extremes[1] = point
    if count > _CHART_LIMIT:
        selected = {samples[0], previous}
        for pair in buckets.values():
            selected.update(pair)
        samples = sorted(selected)
    return {
        "samples": [[datetime.fromtimestamp(t, UTC).isoformat(), bpm] for t, bpm in samples],
        "count": count, "min": low, "mean": total / count if count else None, "max": high,
        "downsampled": count > len(samples),
    }


def details(db: Database, uid: int, rid: str, *, include_heart: bool = True) -> dict | None:
    """Only the stored workout attached to this owner's route determines the interval."""
    if not isinstance(rid, str) or not re.fullmatch("[0-9a-f]{32}", rid):
        return None
    with db._read_snapshot() as conn:
        row = conn.execute("""
            SELECT w.started_at, w.ended_at, w.duration_s, w.source_name, w.active_kcal,
                   w.distance_m, w.avg_heart_rate, w.elevation_m, w.effort,
                   (SELECT max(p.max_heart_rate) FROM apple_health_phone_id p
                    WHERE p.user_id=w.user_id AND p.workout_id=w.workout_id) AS max_heart_rate
            FROM apple_health_route r JOIN apple_health_workout w USING(user_id, workout_id)
            WHERE r.user_id=? AND r.route_id=?
        """, (uid, rid)).fetchone()
        if row is None:
            return None
        try:
            start = datetime.fromisoformat(row["started_at"])
            end = datetime.fromisoformat(row["ended_at"])
            if start.tzinfo is None or end.tzinfo is None:
                return None
            start, end = start.astimezone(UTC), end.astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            return None
        elapsed = (end - start).total_seconds()
        if not 0 < elapsed <= MAX_WORKOUT_SECONDS:
            return None
        workout = dict(row)
        workout.update(started_at=start.isoformat(), ended_at=end.isoformat(), elapsed_s=elapsed)
        # A device's display name can contain its owner's name.
        source = (row["source_name"] or "").casefold()
        workout["source_name"] = next((s for s in _SOURCES if s.casefold() in source), None)
        if not include_heart:
            return {"workout": workout}
        return {"workout": workout, "heart_rate": _heart_rate(conn, uid, start.timestamp(), end.timestamp())}
