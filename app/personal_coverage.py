"""Owner-only inventory of stored phone records, independent of sync log pages."""
from __future__ import annotations

from datetime import datetime

from .personal_health import METRICS, SLEEP


def inventory(db, uid, tz):
    # Capture a high-water mark first. Never hold the shared DB transaction
    # while counting an entire multi-million-row journal.
    with db._conn() as conn:
        end = conn.execute("SELECT coalesce(max(rowid), 0) FROM phone_health_sample").fetchone()[0]
        linked, identities, tracks, earliest, latest = conn.execute("""
            SELECT count(DISTINCT p.workout_id), count(*), count(DISTINCT r.route_id),
                   min(w.started_at), max(w.started_at)
              FROM apple_health_phone_id p JOIN apple_health_workout w USING (user_id, workout_id)
              LEFT JOIN apple_health_route r USING (user_id, workout_id)
             WHERE p.user_id=?
        """, (uid,)).fetchone()

    def day(value):
        if value is None:
            return None
        dt = (datetime.fromisoformat(value).astimezone(tz) if isinstance(value, str)
              else datetime.fromtimestamp(value, tz))
        return dt.date().isoformat()

    totals = {}
    for start in range(0, end, 20000):
        with db._conn() as conn:
            # Use bounded rowid ranges instead of following random UUIDs
            # through the unique sample index to look up every timestamp.
            rows = conn.execute("""
                SELECT kind, count(*), min(started), max(started)
                FROM phone_health_sample NOT INDEXED
                WHERE rowid>? AND rowid<=? AND user_id=? GROUP BY kind
            """, (start, min(start + 20000, end), uid)).fetchall()
        for kind, count, first, last in rows:
            n, lo, hi = totals.get(kind, (0, first, last))
            totals[kind] = n + count, min(lo, first), max(hi, last)

    series = [{"label": "Workouts", "count": linked, "first": day(earliest), "last": day(latest)}]
    for kind in (*METRICS, SLEEP):
        n, lo, hi = totals.get(kind, (0, None, None))
        series.append({"label": "Sleep" if kind == SLEEP else METRICS[kind][0],
                       "count": n, "first": day(lo), "last": day(hi)})
    return {"series": series, "routes": tracks, "workout_ids": identities,
            "samples": sum(row["count"] for row in series[1:])}
