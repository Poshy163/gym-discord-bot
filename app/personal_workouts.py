"""Group recordings of one workout without changing any source records."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime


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


def _matches(left, right, same):
    """Only accept unambiguous pairs, allowing one second of rounding."""
    by_second = defaultdict(list)
    for j, row in enumerate(right):
        start = _time(row.get("started_at"))
        if start is not None:
            by_second[int(start)].append((start, j))
    candidates = {}
    uses = Counter()
    for i, row in enumerate(left):
        start = _time(row.get("started_at"))
        if start is None:
            continue
        indices = [j for second in range(int(start) - 1, int(start) + 2)
                   for other, j in by_second.get(second, ())
                   if abs(start - other) <= 1 and same(row, right[j])]
        uses.update(indices)
        if len(indices) == 1:
            candidates[i] = indices[0]
    return {i: j for i, j in candidates.items() if uses[j] == 1}


def groups(data: dict) -> list[dict]:
    """Reference the original API arrays so edits and import checks retain their IDs."""
    apple, hevy, strava = data["apple"], data["hevy"]["workouts"], data["strava"]["workouts"]
    rows = [{"apple": i} for i in range(len(apple))]
    # Hevy has no end time. Require explicit attribution or a strength
    # workout. A simultaneous walk or run is not a lift.
    paired = _matches(apple, hevy, lambda a, h: (
        (a.get("source_name") or "").strip().casefold() == "hevy"
        or _activity_key(a.get("activity")) == "strength"
    ))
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
