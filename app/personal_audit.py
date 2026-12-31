"""On-demand journal checks. Return dates and counts, never raw samples."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import pairwise

from . import (
    personal,
    personal_health,
    personal_log_audit,
    personal_phone,
    personal_strava,
    personal_training_audit,
    personal_workouts,
)

DAY = timedelta(days=1)


def _gaps(dates):
    """Only report interior gaps. A day without a sample need not be an import failure."""
    ordered = sorted(dates)
    return [[(a + DAY).isoformat(), (b - DAY).isoformat(), (b - a).days - 1]
            for a, b in pairwise(ordered) if b - a > DAY][::-1]


def sample_report(db, uid, tz):
    dates = defaultdict(set)
    counts, same, cross = Counter(), Counter(), Counter()
    repeated_days = defaultdict(Counter)
    fingerprints, sources = set(), set()
    last_anchor, midnight = None, float("-inf")
    with db._read_snapshot() as conn:
        # The unique key normally rules these out. Check the stored IDs
        # independently of the content matches below, including older databases.
        duplicate_ids = sum(n - 1 for (n,) in conn.execute("""
            SELECT count(*) FROM phone_health_sample WHERE user_id=?
            GROUP BY kind, sample_id HAVING count(*) > 1
        """, (uid,)))
        # The time index puts every identical sample together, including
        # non-adjacent uploads. Bound memory by one timestamp, not the archive.
        rows = conn.execute("""
            SELECT anchor,kind,started,ended,quantity,stage,source
            FROM phone_health_sample WHERE user_id=? ORDER BY anchor
        """, (uid,))
        for anchor, kind, start, end, value, stage, source in rows:
            if anchor >= midnight:
                day = datetime.fromtimestamp(anchor, tz).date()
                midnight = personal_health._bounds(day, tz)[1]
            if anchor != last_anchor:
                fingerprints.clear()
                sources.clear()
                last_anchor = anchor
            counts[kind] += 1
            dates[kind].add(day)
            if kind == personal_health.SLEEP and stage in ("core", "deep", "rem", "asleep"):
                dates["asleep"].add(day)
            if kind in personal_health.ADDITIVE and end is not None and end > midnight:
                extra = day + DAY
                while personal_health._bounds(extra, tz)[0] < end:
                    dates[kind].add(extra)
                    extra += DAY
            key = (kind, start, end, value, stage)
            if (key, source) in sources:
                same[kind] += 1
                repeated_days[kind][day] += 1
            elif key in fingerprints:
                cross[kind] += 1
            fingerprints.add(key)
            sources.add((key, source))

    series = []
    labels = {k: v[0] for k, v in personal_health.METRICS.items()}
    labels[personal_health.SLEEP] = "Sleep"
    for kind, label in labels.items():
        observed = dates[kind]
        gaps = _gaps(observed) if kind != "weight_body_mass" else []
        series.append({
            "label": label, "count": counts[kind], "days": len(observed),
            "first": min(observed).isoformat() if observed else None,
            "last": max(observed).isoformat() if observed else None,
            "gaps": gaps, "missing": sum(g[2] for g in gaps) if kind != "weight_body_mass" else None,
            "same": same[kind], "cross": cross[kind],
            "repeats": [[d.isoformat(), n] for d, n in sorted(repeated_days[kind].items(), reverse=True)],
        })
    asleep_gaps = _gaps(dates["asleep"])
    return {"series": series, "samples": sum(counts.values()), "duplicate_ids": duplicate_ids,
            "asleep_days": len(dates["asleep"]), "asleep_gaps": asleep_gaps,
            "asleep_first": min(dates["asleep"]).isoformat() if dates["asleep"] else None,
            "asleep_last": max(dates["asleep"]).isoformat() if dates["asleep"] else None}


def report(db, uid, tz):
    result = sample_report(db, uid, tz)
    data = personal.summary(db, uid, tz)
    data["strava"] = personal_strava.status(db, uid)
    data["workout_groups"] = personal_workouts.groups(data)
    result["logs"] = [*personal_training_audit.audit(db, uid, tz, data),
                      *personal_log_audit.audit(db, uid, tz, data)]
    result["skipped"] = personal_phone.status(db, uid)["skipped"]
    return result
