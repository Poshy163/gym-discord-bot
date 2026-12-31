"""Read-only checks of one journal's grouped workouts and source links."""

from collections import Counter
from datetime import datetime
from hashlib import sha256

from .personal_apple import _activity_key
from .personal_workouts import _time

_SOURCE = {"apple": "Apple", "hevy": "Hevy", "strava": "Strava", "cardio": "cardio"}


def _section(label, count, detail, review=()):
    return {"label": label, "count": count, "detail": detail, "review": sorted(review, reverse=True)}


def _count(number, noun):
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _note(tz, stamp, reason):
    stamp = _time(stamp)
    date = datetime.fromtimestamp(stamp, tz).strftime("%Y-%m-%d %H:%M:%S") if stamp is not None else "Undated"
    return f"{date} · {reason}"


def _similar(left, right, gap):
    """Review hints only. Hevy has no end time, so require a stronger start match."""
    start_a, _, source_a, a = left
    start_b, _, source_b, b = right
    if "hevy" in (source_a, source_b):
        if source_a == source_b:
            return gap <= 1 or (gap <= 60 and a.get("title") and a["title"] == b.get("title"))
        other = b if source_a == "hevy" else a
        return gap <= 60 and (_activity_key(other.get("activity") or "") == "strength"
                              or (other.get("source_name") or "").casefold() == "hevy")

    sports = {_activity_key(w.get("activity") or "") for w in (a, b)}
    if len(sports) > 1 and not sports.intersection({"workout", "other", "exercise"}):
        return False
    x, y = a.get("distance_m"), b.get("distance_m")
    if x and y and abs(x - y) > max(50, max(x, y) * .05):
        return False

    def durations(w, start):
        end = _time(w.get("ended_at"))
        values = (w.get("duration_s"), w.get("elapsed_time_s"), w.get("minutes", 0) * 60,
                  end - start if end else None)
        return {d for d in values if d and d > 0}

    return any(gap <= min(x, y) * .2 and abs(x - y) <= max(5, min(x, y) * .05)
               for x in durations(a, start_a) for y in durations(b, start_b))


def _overlaps(sources, groups, tz):
    entries = []
    for session, group in enumerate(groups):
        for source, index in group.items():
            row = sources[source][index]
            stamp = _time(row.get("started_at") or row.get("logged_at"))
            if stamp is not None:
                entries.append((stamp, session, source, row))
    entries.sort(key=lambda e: e[0])
    # Compare recordings only across separate journal sessions. Multiple
    # matching sources for the same pair still produce just one review item.
    flagged = {}
    for i, right in enumerate(entries):
        for j in range(i - 1, -1, -1):
            left = entries[j]
            gap = right[0] - left[0]
            if gap > 120:
                break
            key = tuple(sorted((left[1], right[1])))
            if key[0] == key[1] or key in flagged or not _similar(left, right, gap):
                continue
            a, b = _SOURCE[left[2]], _SOURCE[right[2]]
            who = f"Two {a} records" if a == b else f"{a} and {b}"
            when = datetime.fromtimestamp(left[0], tz).strftime("%Y-%m-%d %H:%M:%S")
            flagged[key] = f"{when} · {who} appear as separate sessions with similar timing."
    return flagged.values()


def _apple(conn, uid, tz, workouts, standalone):
    stored, linked, aliases = conn.execute("""
        SELECT count(*), count(p.n), coalesce(sum(p.n - 1), 0)
        FROM apple_health_workout w LEFT JOIN (
            SELECT workout_id, count(*) n FROM apple_health_phone_id WHERE user_id=? GROUP BY workout_id
        ) p USING(workout_id) WHERE w.user_id=?
    """, (uid, uid)).fetchone()
    apple = _section("Apple workouts", stored,
                     f"{len(workouts)} shown after grouping, {standalone} standalone. "
                     f"{linked} linked to phone imports, {_count(aliases, 'additional phone ID')} already combined.")
    seen, routes, review = set(), set(), []
    for row in conn.execute("""
        SELECT w.started_at, r.route_id, r.points_zlib FROM apple_health_route r
        LEFT JOIN apple_health_workout w USING(user_id, workout_id) WHERE r.user_id=?
    """, (uid,)):
        routes.add(row["route_id"])
        # Compare the compressed, time-stamped tracks without decoding locations.
        fingerprint = sha256(row["points_zlib"]).digest()
        if fingerprint in seen:
            review.append(_note(tz, row["started_at"], "Identical GPS track on two workouts."))
        seen.add(fingerprint)
        if not row["started_at"]:
            review.append(_note(tz, None, "Stored GPS track has no matching workout."))
    shown = set()
    for row in workouts:
        key = row.get("route_id")
        if row.get("has_route") and key not in routes:
            review.append(_note(tz, row["started_at"], "Workout references a missing GPS track."))
        elif key in shown:
            review.append(_note(tz, row["started_at"], "GPS track appears on multiple workouts."))
        if key in routes:
            shown.add(key)
    missing = sum(not w.get("has_route") for w in workouts)
    gps = _section("GPS routes", len(routes),
                   f"{len(shown)} shown on Apple workouts. {_count(missing, 'workout')} without GPS. "
                   "Indoor sessions often have no route.", review)
    return apple, gps


def _lifts(conn, uid, tz, lifts):
    sessions = {row["workout_id"]: row for row in conn.execute("""
        SELECT workout_id, started_at, lifts_linked FROM hevy_imported
        WHERE user_id=? AND retracted_at IS NULL
    """, (uid,))}
    review = []
    counts = Counter()
    repeated = legacy = 0
    for key, stamp, n in conn.execute("""
        SELECT hevy_workout_id, min(logged_at), count(*) FROM lifts
        WHERE user_id=? AND (hevy_workout_id IS NOT NULL OR raw LIKE 'hevy:%')
        GROUP BY hevy_workout_id, equipment, bodyweight_add, weight_kg, reps
    """, (uid,)):
        if key is None:
            legacy += n
            continue
        if key not in sessions and key not in counts:
            review.append(_note(tz, stamp, "Lift sets have no active Hevy workout."))
        counts[key] += n
        repeated += n - 1
    for key, row in sessions.items():
        if row["lifts_linked"] is not None and row["lifts_linked"] != counts[key]:
            review.append(_note(tz, row["started_at"], "Hevy set count differs from the import record."))
    manual = Counter((r["logged_at"], r["equipment"], r["weight_kg"], r["bw"], r["reps"])
                     for r in lifts if not r["hevy"])
    for fields, n in manual.items():
        if n > 1:
            review.append(_note(tz, fields[0], f"{n} matching manual sets at one time. These may be intentional."))
    return _section("Lift sets", len(lifts),
                    f"{counts.total()} with Hevy workout IDs, {_count(legacy, 'older Hevy set')} without IDs. "
                    f"{_count(manual.total(), 'manual set')}. "
                    f"{_count(repeated, 'repeated set')} within linked workouts, counted only as sets.", review)


def audit(db, uid, tz, data):
    """Use the existing dashboard grouping without modifying any recordings."""
    groups = data["workout_groups"]
    sources = {"apple": data["apple"], "hevy": data["hevy"]["workouts"],
               "strava": data["strava"]["workouts"], "cardio": data["cardio"]}
    single = Counter(next(iter(g)) for g in groups if len(g) == 1)
    history = _section("Training sessions", len(groups),
                       f"{_count(sum(map(len, sources.values())), 'record')}. "
                       f"{_count(len(groups) - single.total(), 'session')} with multiple sources. "
                       "Checked separate starts within two minutes.",
                       _overlaps(sources, groups, tz))
    with db._read_snapshot() as conn:
        apple, gps = _apple(conn, uid, tz, sources["apple"], single["apple"])
        sets = _lifts(conn, uid, tz, data["lifts"])
        empty = conn.execute("""
            SELECT logged_at FROM cardio_sessions s WHERE user_id=? AND NOT EXISTS (
                SELECT 1 FROM cardio_session_segments WHERE session_id=s.id
            )
        """, (uid,)).fetchall()
    legacy = sum(w.get("same_time_lifts") or 0 for w in sources["hevy"])
    linked = sum("strava" in g and "cardio" in g for g in groups)
    missing = [_note(tz, w.get("started_at"), "Strava activity references a missing cardio session.")
               for g in groups if "strava" in g and "cardio" not in g
               if (w := sources["strava"][g["strava"]]).get("cardio_session_id") is not None]
    return [
        history, apple, gps,
        _section("Hevy workouts", len(sources["hevy"]),
                 f"{single['hevy']} standalone. {_count(legacy, 'older set')} matched by time only."),
        sets,
        _section("Strava activities", len(sources["strava"]),
                 f"{single['strava']} standalone. {linked} linked to cardio sessions.", missing),
        _section("Cardio sessions", len(sources["cardio"]) + len(empty),
                 f"{single['cardio']} standalone. Multi-part sessions count once.",
                 [_note(tz, stamp, "Cardio session has no saved segments.") for stamp, in empty]),
    ]
