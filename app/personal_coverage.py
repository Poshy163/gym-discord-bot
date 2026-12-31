"""Owner-only inventory of stored phone records, independent of sync log pages."""
from __future__ import annotations

from datetime import datetime

from .personal_health import METRICS, SLEEP


def inventory(db, uid, tz):
    with db._read_snapshot() as conn:
        linked, identities, tracks, earliest, latest = conn.execute("""
            SELECT count(DISTINCT p.workout_id), count(*), count(DISTINCT r.route_id),
                   min(w.started_at), max(w.started_at)
              FROM apple_health_phone_id p JOIN apple_health_workout w USING (user_id, workout_id)
              LEFT JOIN apple_health_route r USING (user_id, workout_id)
             WHERE p.user_id=?
        """, (uid,)).fetchone()

        totals = {}
        start = -(2**63)
        while start < 2**63:
            # Use bounded rowid ranges instead of following random UUIDs
            # through the unique sample index. Seek past deleted ranges.
            first_row = conn.execute("""
                SELECT rowid FROM phone_health_sample NOT INDEXED
                WHERE rowid>=? AND user_id=? ORDER BY rowid LIMIT 1
            """, (start, uid)).fetchone()
            if not first_row:
                break
            end = min(first_row[0] + 19_999, 2**63 - 1)
            rows = conn.execute("""
                SELECT kind, count(*), min(started), max(started)
                FROM phone_health_sample NOT INDEXED
                WHERE rowid BETWEEN ? AND ? AND user_id=? GROUP BY kind
            """, (first_row[0], end, uid)).fetchall()
            start = end + 1
            for kind, count, first, last in rows:
                n, lo, hi = totals.get(kind, (0, first, last))
                totals[kind] = n + count, min(lo, first), max(hi, last)

    def day(value):
        if value is None:
            return None
        dt = (datetime.fromisoformat(value).astimezone(tz) if isinstance(value, str)
              else datetime.fromtimestamp(value, tz))
        return dt.date().isoformat()

    series = [{"label": "Workouts", "count": linked, "first": day(earliest), "last": day(latest)}]
    for kind in (*METRICS, SLEEP):
        n, lo, hi = totals.get(kind, (0, None, None))
        series.append({"label": "Sleep" if kind == SLEEP else METRICS[kind][0],
                       "count": n, "first": day(lo), "last": day(hi)})
    return {"series": series, "routes": tracks, "workout_ids": identities,
            "samples": sum(row["count"] for row in series[1:])}
