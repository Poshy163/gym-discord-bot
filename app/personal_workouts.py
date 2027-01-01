"""Group recordings of one workout without changing any source records."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

REVIEW_SECONDS = 120


def _time(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.timestamp() if dt.tzinfo else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _activity_key(activity):
    # Shortcuts often add Indoor/Outdoor. Legacy XML uses HealthKit's
    # long names while the exporter uses names from Fitness.
    name = "".join(ch for ch in (activity or "").casefold() if ch.isalnum())
    name = name.removeprefix("hkworkoutactivitytype").removeprefix("indoor").removeprefix("outdoor")
    return {
        "traditionalstrengthtraining": "strength", "functionalstrengthtraining": "strength",
        "weighttraining": "strength", "running": "run", "trailrun": "run",
        "walking": "walk", "cycling": "ride", "mountainbikeride": "ride",
        "hiking": "hike", "swimming": "swim", "rowing": "row",
        "highintensityintervaltraining": "hiit", "strengthtraining": "strength",
        "swimbikerun": "multisport", "skatingsports": "skating", "surfingsports": "surfing",
        "wheelchairrunpace": "wheelchairrun", "wheelchairwalkpace": "wheelchairwalk",
    }.get(name, name)


def _same_strava(apple, strava):
    # Generic Strava "Workout" is common for Apple Watch cardio. Require
    # compatible durations even when Strava has no more specific sport.
    sport = _activity_key(strava.get("activity"))
    if sport not in ("", "workout", "other", _activity_key(apple.get("activity"))):
        return False
    a, b = apple.get("distance_m"), strava.get("distance_m")
    if a and b and abs(a - b) > max(25, a * .02):
        return False
    end = _time(apple.get("ended_at"))
    elapsed = strava.get("elapsed_time_s")
    if end is not None and elapsed:
        return abs(end - _time(apple["started_at"]) - elapsed) <= 2
    duration = strava.get("duration_s")
    return bool(duration and abs(apple["duration_s"] - duration) <= 2)


def _candidates(left, right, same, window):
    """Only scan the start's time bucket and its two neighbours."""
    buckets = defaultdict(list)
    for j, row in enumerate(right):
        start = _time(row.get("started_at"))
        if start is not None:
            buckets[int(start // window)].append((start, j))
    for i, row in enumerate(left):
        start = _time(row.get("started_at"))
        if start is None:
            continue
        bucket = int(start // window)
        yield i, [j for key in (bucket - 1, bucket, bucket + 1)
                  for other, j in buckets.get(key, ())
                  if abs(start - other) <= window and same(row, right[j])]


def _matches(left, right, same, *, window=1):
    """Require a unique candidate on both sides of the start-time window."""
    candidates = {}
    uses = Counter()
    for i, indices in _candidates(left, right, same, window):
        uses.update(indices)
        if len(indices) == 1:
            candidates[i] = indices[0]
    return {i: j for i, j in candidates.items() if uses[j] == 1}


def _hevy_candidate(apple, _hevy):
    return ((apple.get("source_name") or "").strip().casefold() == "hevy"
            or _activity_key(apple.get("activity")) == "strength")


def hevy_review(data: dict) -> list[dict]:
    """Flag nearby recordings in separate sessions without forcing a match."""
    sessions = {(src, index): session for session, group in enumerate(data["workout_groups"])
                for src, index in group.items() if src in ("apple", "hevy")}
    flagged = {}
    for i, indices in _candidates(data["apple"], data["hevy"]["workouts"], _hevy_candidate, REVIEW_SECONDS):
        for j in indices:
            # Two nearby sessions may each have both sources. As in the
            # audit, count a pair of sessions only once in the warning.
            a, b = sessions["apple", i], sessions["hevy", j]
            if a != b:
                flagged.setdefault((min(a, b), max(a, b)), {"apple": i, "hevy": j})
    return list(flagged.values())


def _hevy_drift(apple, hevy):
    """Corroborate a small clock difference between Hevy and its Health export."""
    if ((apple.get("source_name") or "").strip().casefold() != "hevy"
            or _activity_key(apple.get("activity")) != "strength"):
        return False
    start = _time(apple["started_at"])
    duration = hevy.get("duration_s")
    weighted = (hevy.get("lifts_linked") or 0) > 0
    if duration is None:
        # Without a duration require a linked lift and a short phone delay.
        return weighted and 1 < start - _time(hevy["started_at"]) <= 5
    # Bodyweight-only sessions have sets but no imported weighted lifts.
    # Require both the original sets and matching times in that case.
    if not weighted and (hevy.get("set_count") or 0) <= 0:
        return False
    end = _time(apple.get("ended_at"))
    # The phone reports active time separately from elapsed time across pauses.
    lengths = (apple.get("duration_s"), end - start if end is not None else None)
    return any(n and n > 0 and abs(n - duration) <= min(60, min(n, duration) * .05)
               for n in lengths)


def groups(data: dict) -> list[dict]:
    """Reference the original API arrays so edits and import checks retain their IDs."""
    apple, hevy, strava = data["apple"], data["hevy"]["workouts"], data["strava"]["workouts"]
    rows = [{"apple": i} for i in range(len(apple))]
    paired = _matches(apple, hevy, _hevy_candidate)
    for i, j in paired.items():
        rows[i]["hevy"] = j
    for i, j in _matches(apple, strava, _same_strava).items():
        rows[i]["strava"] = j

    used_hevy = set(paired.values())
    used_strava = {r["strava"] for r in rows if "strava" in r}
    # For a direct Hevy/Strava pair require a matching title or weight training.
    direct = _matches(hevy, strava, lambda h, s: (
        _activity_key(s.get("activity")) == "strength"
        or (h.get("title") and h["title"] == s.get("title") and s["title"] != "Workout")
    ))
    # Exact pairs win. Check the wider window against *all* candidates so
    # removing one matched record cannot make an ambiguous pair look unique.
    for i, j in _matches(apple, hevy, _hevy_candidate, window=10).items():
        if i in paired or j in used_hevy or not _hevy_drift(apple[i], hevy[j]):
            continue
        # Preserve a direct Hevy/Strava link, including its cardio log, only
        # when the phone recording also agrees with that activity.
        s = direct.get(j)
        if s is not None and rows[i].get("strava") != s:
            if s in used_strava or "strava" in rows[i] or not _same_strava(apple[i], strava[s]):
                continue
            rows[i]["strava"] = s
            used_strava.add(s)
        rows[i]["hevy"] = j
        used_hevy.add(j)

    for i in range(len(hevy)):
        if i in used_hevy:
            continue
        row = {"hevy": i}
        if i in direct and direct[i] not in used_strava:
            row["strava"] = direct[i]
            used_strava.add(direct[i])
        rows.append(row)
    rows.extend({"strava": i} for i in range(len(strava)) if i not in used_strava)

    # Only an existing database link can absorb a manually logged session.
    cardio = {r["id"]: i for i, r in enumerate(data["cardio"])}
    for row in rows:
        if "strava" in row:
            key = strava[row["strava"]].get("cardio_session_id")
            if key in cardio:
                row["cardio"] = cardio.pop(key)
    rows.extend({"cardio": i} for i in cardio.values())
    return rows
