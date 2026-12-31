"""Private Apple workout routes, separate from routine dashboard reads."""

from __future__ import annotations

import json
import re
import zlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .db import Database

MAX_POINTS = 100_000
MAX_BATCH_POINTS = 500_000
_MAX_BYTES = 16 * 1024**2
_MARGIN = timedelta(minutes=5)


def _coordinate(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError("Invalid GPS coordinate.")
    return value


def encode(points: list, started_at: str, ended_at: str) -> dict:
    """Validate and compress before taking SQLite's write lock."""
    if not 1 <= len(points) <= MAX_POINTS:
        raise ValueError("Invalid route length.")
    earliest = datetime.fromisoformat(started_at) - _MARGIN
    latest = datetime.fromisoformat(ended_at) + _MARGIN
    samples = []
    altitudes = 0
    for point in points:
        stamp = point.get("t") if isinstance(point, dict) else None
        if not isinstance(stamp, str) or len(stamp) > 48 or stamp[10:11] != "T":
            raise ValueError("Invalid GPS time.")
        when = datetime.fromisoformat(stamp)
        if when.tzinfo is None or not earliest <= when <= latest:
            raise ValueError("GPS time outside workout.")
        when = when.astimezone(UTC)
        sample = {
            "t": when.isoformat().replace("+00:00", "Z"),
            "lat": _coordinate(point.get("lat"), -90, 90),
            "lon": _coordinate(point.get("lon"), -180, 180),
        }
        if point.get("alt") is not None:
            sample["alt"] = _coordinate(point["alt"], -12_000, 100_000)
            altitudes += 1
        samples.append((when, sample))

    # HealthKit may return several route segments out of order and timestamp
    # multiple points to the same second. Keep such points in their input order.
    samples.sort(key=lambda pair: pair[0])
    span = samples[-1][0] - samples[0][0]
    payload = json.dumps([p for _, p in samples], separators=(",", ":"), allow_nan=False)
    if len(payload) > _MAX_BYTES:
        raise ValueError("Route is too large.")
    return {
        "point_count": len(samples),
        "altitude_count": altitudes,
        "span_ms": round(span.total_seconds() * 1000),
        "points_zlib": zlib.compress(payload.encode("ascii"), level=3),
    }


def save(conn, uid: int, workout_id: str, route: dict) -> bool:
    """A retry must not erase a longer track, altitude samples or the route URL."""
    params = {**route, "owner": uid, "workout_id": workout_id, "route_id": uuid4().hex}
    saved = conn.execute("""
        INSERT INTO apple_health_route AS r
            (user_id, workout_id, route_id, point_count, altitude_count, span_ms, points_zlib)
        VALUES (:owner, :workout_id, :route_id, :point_count, :altitude_count, :span_ms, :points_zlib)
        ON CONFLICT(user_id, workout_id) DO UPDATE SET
            point_count=excluded.point_count, altitude_count=excluded.altitude_count,
            span_ms=excluded.span_ms, points_zlib=excluded.points_zlib
        WHERE excluded.point_count >= r.point_count AND excluded.altitude_count >= r.altitude_count
            AND excluded.span_ms >= r.span_ms - 1000
            AND (excluded.point_count > r.point_count OR excluded.altitude_count > r.altitude_count)
    """, params).rowcount
    if saved:
        return True
    # A matching retry can repair unreadable data. Leave equal-quality,
    # healthy tracks alone and never decompress byte-identical replays.
    row = conn.execute("""
        SELECT points_zlib, point_count FROM apple_health_route
        WHERE user_id=:owner AND workout_id=:workout_id
            AND point_count=:point_count AND altitude_count=:altitude_count
            AND :span_ms >= span_ms - 1000 AND points_zlib<>:points_zlib
    """, params).fetchone()
    if row is None or _decode(row) is not None:
        return False
    conn.execute("""
        UPDATE apple_health_route SET points_zlib=:points_zlib, span_ms=:span_ms
        WHERE user_id=:owner AND workout_id=:workout_id
    """, params)
    return True


def get_route(db: Database, uid: int, route_id: str) -> list[dict] | None:
    if not isinstance(route_id, str) or not re.fullmatch("[0-9a-f]{32}", route_id):
        return None
    with db._read_snapshot() as conn:
        row = conn.execute("""
            SELECT points_zlib, point_count FROM apple_health_route
            WHERE user_id=? AND route_id=?
        """, (uid, route_id)).fetchone()
    return _decode(row) if row else None


def _decode(row) -> list[dict] | None:
    try:
        decoder = zlib.decompressobj()
        payload = decoder.decompress(row["points_zlib"], _MAX_BYTES + 1)
        if not decoder.eof or decoder.unused_data or len(payload) > _MAX_BYTES:
            return None
        points = json.loads(payload)
    except (ValueError, TypeError, RecursionError, zlib.error):
        return None
    if isinstance(points, list) and len(points) == row["point_count"]:
        return points
    return None
