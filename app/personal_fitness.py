"""Private training and nutrition data for the dashboard's selected profile.

The caller supplies the profile and display timezone. Request bodies never
select an owner. Historical rows span guilds, while new local rows use guild 0.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone, tzinfo

from . import cardio, dayspans, targets
from .aliases import canonicalize
from .calories import format_servings, normalize_food, parse_meal_items
from .db import Database
from .parser import Lift

_LOCAL = "Personal"
_HEVY = "(hevy_workout_id IS NOT NULL OR COALESCE(raw LIKE 'hevy:%', 0))"

# A calorie and a protein entry from one source form one meal. In particular,
# two unrelated entries with the same timestamp (or NULL IDs) must stay apart.
# Only join matching notes to avoid an edit overwriting a different food label.
_PAIR = "c.user_id = p.user_id AND c.message_id = p.message_id AND c.note IS p.note"
_MEALS = f"""
    SELECT 'c' || c.id AS id, c.id AS cid, p.id AS pid, c.note, c.kcal,
           p.grams AS protein_g, c.logged_at
    FROM calorie_entries c LEFT JOIN protein_entries p ON {_PAIR}
    WHERE c.user_id = :owner
    UNION ALL
    SELECT 'p' || p.id, NULL, p.id, p.note, NULL, p.grams, p.logged_at
    FROM protein_entries p LEFT JOIN calorie_entries c ON {_PAIR}
    WHERE p.user_id = :owner AND c.id IS NULL
"""


def _sessions(conn: sqlite3.Connection, owner: int) -> list[dict]:
    """Read all segments in one query, including historical multi-part sessions."""
    sessions = {}
    for row in conn.execute(
        """SELECT s.id, s.difficulty, s.logged_at, s.program_name, t.activity,
                  t.minutes, t.level, t.incline_degrees, t.speed
           FROM cardio_sessions s JOIN cardio_session_segments t ON s.id = t.session_id
           WHERE s.user_id = ? ORDER BY s.logged_at DESC, s.id DESC, t.position""",
        (owner,),
    ):
        key = row["id"]
        if key not in sessions:
            sessions[key] = {
                "id": key, "difficulty": row["difficulty"], "logged_at": row["logged_at"],
                "program_name": row["program_name"], "segments": [], "minutes": 0,
            }
        session = sessions[key]
        session["segments"].append({
            k: row[k] for k in ("activity", "minutes", "level", "incline_degrees", "speed")
        })
        session["minutes"] += row["minutes"]
    for session in sessions.values():
        session["multi"] = len(session["segments"]) > 1
        session["activity"] = " + ".join(s["activity"] for s in session["segments"])
    return list(sessions.values())


def _recipes(db, owner, foods):
    """Compute saved meals from current servings and flag deleted ingredients."""
    lookup = {food["name"]: food for food in foods}
    for row in db.calorie_meal_list(owner):
        saved = db.calorie_meal_get(owner, row["name"])
        if not saved:
            continue
        display, items = saved
        missing, labels, kcal, protein = [], [], 0, None
        for servings, name in items:
            labels.append(f"{format_servings(servings)}x {name}" if servings != 1 else name)
            food = lookup.get(name) or db.calorie_food_get(0, owner, name)
            if not food:
                missing.append(name)
                continue
            kcal += servings * food["kcal"]
            if food["protein_g"] is not None:
                protein = (protein or 0) + servings * food["protein_g"]
        yield {
            "name": row["name"], "display": display, "text": ", ".join(labels),
            "kcal": None if missing else kcal, "protein_g": None if missing else protein,
            "missing": missing,
        }


def summary(db: Database, user_id: int, tz: tzinfo) -> dict:
    """Return this profile's history and progress without credentials or member IDs."""
    with db._conn() as conn:
        lifts = [dict(r) for r in conn.execute(
            f"""SELECT id, equipment, weight_kg, reps, bodyweight_add AS bw,
                       logged_at, {_HEVY} AS hevy, hevy_assisted AS assisted FROM lifts
                WHERE user_id = ? ORDER BY logged_at DESC, id DESC""", (user_id,),
        )]
        sessions = _sessions(conn, user_id)
        meals = [dict(r) for r in conn.execute(
            f"""SELECT id, note, kcal, protein_g, logged_at FROM ({_MEALS})
                ORDER BY logged_at DESC, COALESCE(cid,pid) DESC""", {"owner": user_id},
        )]
    # Added weight and absolute load have different units for goal comparisons.
    bests = {}
    for lift in lifts:
        if lift["assisted"]:
            continue  # Higher assistance is not a heavier lift.
        key = (lift["equipment"], lift["bw"])
        if key not in bests or bests[key]["best"] <= lift["weight_kg"]:
            bests[key] = {
                "equipment": lift["equipment"], "bw": lift["bw"],
                "best": lift["weight_kg"], "set_on": lift["logged_at"],
            }
    goals = [dict(r) for r in db.goal_list(0, user_id)]
    for goal in goals:
        best = bests.get((goal["equipment"], goal["bw"]))
        goal["current_best"] = best["best"] if best else 0

    today = datetime.now(tz).date()
    start, end = dayspans.today_window(tz)
    rules = db.nutrition_target_rows(user_id)
    link = db.protein_bw_link_get(user_id)
    foods = [dict(r) for r in db.calorie_food_list(0, user_id)]
    live = targets.resolve(rules, today)
    week = [today + timedelta(days=i) for i in range(7)]
    weekday = targets.resolve(rules, next(d for d in week if not targets.is_weekend(d)))
    weekend = targets.resolve(rules, next(d for d in week if targets.is_weekend(d)))
    return {
        "lifts": lifts,
        "bests": [bests[k] for k in sorted(bests)],
        "goals": goals,
        "cardio": sessions,
        "programs": [
            {k: r[k] for k in ("id", "name", "pace", "segments")}
            for r in db.cardio_program_list(user_id)
        ],
        "meals": meals,
        "foods": foods,
        "recipes": list(_recipes(db, user_id, foods)),
        "today": {
            "kcal": db.calorie_total_between(0, user_id, start, end)[0],
            "protein_g": db.protein_total_between(0, user_id, start, end)[0],
            "target_kcal": live.kcal.value,
            "target_protein_g": live.protein.value,
        },
        "targets": {
            "kcal": weekday.kcal.value, "protein_g": weekday.protein.value,
            "weekend_kcal": weekend.kcal.value if weekend.kcal.split else None,
            "weekend_protein_g": weekend.protein.value if weekend.protein.split else None,
        },
        "grams_per_kg": link["grams_per_kg"] if link else None,
        "stats": {
            "lifts": len(lifts), "exercises": len({r["equipment"] for r in lifts}),
            "cardio_sessions": len(sessions),
            "cardio_minutes": sum(s["minutes"] for s in sessions),
        },
    }


def _text(value, label: str, limit: int = 100) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"Enter {label} (up to {limit} characters).")
    return value.strip()


def _id(value) -> int:
    raw = str(value)
    if not raw.isdecimal() or len(raw) > 19 or not 0 < int(raw) < 2**63:
        raise ValueError("Invalid entry ID.")
    return int(raw)


def _number(data: dict, key: str, low: float, high: float, *, optional=False) -> float | None:
    raw = data.get(key)
    if optional and raw in (None, ""):
        return None
    try:
        if not isinstance(raw, bool) and low <= (value := float(raw)) <= high:
            return value
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"Enter {key.replace('_', ' ')} between {low:g} and {high:g}.")


def _when(data: dict, tz: tzinfo) -> datetime | None:
    raw = data.get("logged_at")
    if raw in (None, ""):
        return None
    try:
        when = datetime.fromisoformat(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=tz)
        utc = when.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Enter a valid date and time.") from None
    if (utc.year < 1900 or utc > datetime.now(timezone.utc)
            or utc.astimezone(when.tzinfo).replace(tzinfo=None) != when.replace(tzinfo=None)):
        raise ValueError("Choose a valid time in the past or present.")
    return utc


def _lift(db, owner, tz, data):
    action = data["action"]
    if action == "lift_delete":
        with db._conn() as conn:
            removed = conn.execute(
                f"DELETE FROM lifts WHERE id = ? AND user_id = ? AND NOT {_HEVY}",
                (_id(data.get("id")), owner),
            ).rowcount
            if not removed:
                raise ValueError("Lift not found or imported from Hevy.")
        return
    equipment = canonicalize(_text(data.get("equipment"), "an exercise"))
    if not equipment:
        raise ValueError("Enter an exercise name.")
    if action == "goal_delete":
        if not db.goal_remove(0, owner, equipment):
            raise ValueError("Goal not found.")
        return
    bw = data.get("bw", False)
    if bw not in (True, False, 0, 1):
        raise ValueError("Invalid bodyweight flag.")
    if action == "goal":
        db.goal_set(0, owner, equipment, _number(data, "target_kg", 0.01, 500), bool(bw))
        return
    weight = _number(data, "weight_kg", 0 if bw else 0.01, 500)
    reps = _number(data, "reps", 1, 1000, optional=True)
    if reps is not None:
        if not reps.is_integer():
            raise ValueError("Enter a whole number of reps.")
        reps = int(reps)
    when = _when(data, tz)
    if data.get("id") is None:
        db.add_lifts(0, owner, _LOCAL, [Lift(equipment, weight, bool(bw), reps=reps)],
                     logged_at=when)
        return
    with db._conn() as conn:
        try:
            changed = conn.execute(
                f"""UPDATE lifts SET equipment = ?, weight_kg = ?, reps = ?,
                           bodyweight_add = ?, logged_at = COALESCE(?, logged_at)
                    WHERE id = ? AND user_id = ? AND NOT {_HEVY}""",
                (equipment, weight, reps, int(bw), when.isoformat() if when else None,
                 _id(data["id"]), owner),
            ).rowcount
        except sqlite3.IntegrityError:
            raise ValueError("This exercise already exists in the original entry.") from None
        if not changed:
            raise ValueError("Lift not found or imported from Hevy.")


def _cardio(db, owner, tz, data):
    action = data["action"]
    if action == "cardio_delete":
        if not db.cardio_session_remove(owner, _id(data.get("id"))):
            raise ValueError("Session not found.")
        return
    if action in ("program", "program_delete"):
        name = _text(data.get("name"), "a program name")
        if action == "program_delete":
            if not db.cardio_program_remove(owner, name):
                raise ValueError("Program not found.")
            return
        pace = _text(data.get("pace", "standard"), "a progression pace")
        if pace not in cardio.PACE_THRESHOLDS:
            raise ValueError("Invalid progression pace.")
        segments = cardio.parse_program(_text(data.get("text"), "the program", 2000))
        db.cardio_program_set(owner, _LOCAL, name, pace, segments)
        return
    difficulty = _text(data.get("difficulty", "just_right"), "a difficulty")
    if difficulty not in cardio.DIFFICULTY_SCORES:
        raise ValueError("Invalid difficulty.")
    when = _when(data, tz)
    if data.get("program_id") is not None:
        if data.get("id") is not None:
            raise ValueError("Log a program as a new session.")
        program = db.cardio_program_get_by_id(owner, _id(data["program_id"]))
        if program is None:
            raise ValueError("Program not found.")
        segments = cardio.segments_from_rows(program["segments"])
        updated = cardio.apply_difficulty(
            segments, difficulty, program["pace"],
            program["progression_score"], program["progression_cursor"],
        )
        db.cardio_session_add(
            owner, segments, difficulty, logged_at=when, program_id=program["id"],
            next_segments=updated.segments, progression_score=updated.score,
            progression_cursor=updated.cursor,
        )
        return
    activity = _text(data.get("activity"), "an activity", 80)
    minutes = _number(data, "minutes", cardio.MIN_MINUTES, cardio.MAX_MINUTES)
    if data.get("id") is None:
        db.cardio_session_add(owner, [cardio.Segment(activity, minutes)], difficulty,
                              logged_at=when)
        return
    entry = _id(data["id"])
    with db._conn() as conn:
        changed = conn.execute(
            """UPDATE cardio_sessions SET difficulty = ?, logged_at = COALESCE(?, logged_at)
               WHERE id = ? AND user_id = ?""",
            (difficulty, when.isoformat() if when else None, entry, owner),
        ).rowcount
        if not changed:
            raise ValueError("Session not found.")
        count = conn.execute(
            "UPDATE cardio_session_segments SET activity = ?, minutes = ? WHERE session_id = ?",
            (activity, minutes, entry),
        ).rowcount
        if count != 1:
            raise ValueError("Only single-activity sessions can be edited.")


def _meal(db, owner, tz, data):
    """Save both macros atomically. Negative source IDs pair local entries only."""
    remove = data["action"] == "meal_delete"
    if not remove:
        kcal = _number(data, "kcal", 0, 6000, optional=True)
        protein = _number(data, "protein_g", 0, 400, optional=True)
        if not kcal and not protein:
            raise ValueError("Enter calories or protein.")
        note = data.get("note")
        note = _text(note, "a note", 250) if note not in (None, "") else None
        when = _when(data, tz)

    with db._conn() as conn:
        old = None
        if remove or data.get("id") is not None:
            old = conn.execute(
                f"SELECT * FROM ({_MEALS}) WHERE id = :key",
                {"owner": owner, "key": _text(data.get("id"), "a meal ID", 20)},
            ).fetchone()
            if old is None:
                raise ValueError("Meal not found.")
        if remove:
            conn.execute("DELETE FROM calorie_entries WHERE user_id = ? AND id = ?",
                         (owner, old["cid"]))
            conn.execute("DELETE FROM protein_entries WHERE user_id = ? AND id = ?",
                         (owner, old["pid"]))
            return
        stamp = when.isoformat() if when else (
            old["logged_at"] if old else datetime.now(timezone.utc).isoformat()
        )
        source = -1 - secrets.randbelow(2**63 - 1)
        for table, column, key, value in (
            ("calorie_entries", "kcal", "cid", kcal),
            ("protein_entries", "grams", "pid", protein),
        ):
            row_id = old[key] if old else None
            if value is None:
                if row_id:
                    conn.execute(f"DELETE FROM {table} WHERE user_id = ? AND id = ?",
                                 (owner, row_id))
            elif row_id:
                conn.execute(
                    f"""UPDATE {table} SET {column} = ?, note = ?, logged_at = ?, message_id = ?
                        WHERE user_id = ? AND id = ?""",
                    (value, note, stamp, source, owner, row_id),
                )
            else:
                conn.execute(
                    f"""INSERT INTO {table}
                        (guild_id, user_id, username, {column}, note, logged_at, message_id)
                        VALUES (0, ?, ?, ?, ?, ?, ?)""",
                    (owner, _LOCAL, value, note, stamp, source),
                )


def _targets(db, owner, data):
    values = {}
    ratio = _number(data, "grams_per_kg", 0.01, 10, optional=True)
    for macro, limit in (("kcal", 20000), ("protein_g", 500)):
        weekend = "weekend_" + macro
        if macro == "protein_g" and ratio is not None:
            values[macro] = values[weekend] = None
            continue
        values[macro] = _number(data, macro, 0.01, limit, optional=True)
        values[weekend] = _number(data, weekend, 0.01, limit, optional=True)
        if values[weekend] is not None and values[macro] is None:
            raise ValueError("Set a weekday target before adding a weekend override.")
    db.web_nutrition_targets_set(
        0, owner, _LOCAL, actor_name="web", grams_per_kg=ratio, **values,
    )


def mutate(db: Database, user_id: int, tz: tzinfo, data: dict) -> None:
    """Apply one dashboard action to the configured owner, or raise ValueError."""
    action = data.get("action")
    if action in ("lift", "lift_delete", "goal", "goal_delete"):
        _lift(db, user_id, tz, data)
    elif action in ("cardio", "cardio_delete", "program", "program_delete"):
        _cardio(db, user_id, tz, data)
    elif action in ("meal", "meal_delete"):
        _meal(db, user_id, tz, data)
    elif action == "targets":
        _targets(db, user_id, data)
    elif action == "food":
        display = _text(data.get("display"), "a food name")
        db.web_food_set(
            0, user_id, _LOCAL, name=normalize_food(display), display=display,
            kcal=_number(data, "kcal", 0.01, 6000),
            protein_g=_number(data, "protein_g", 0, 400, optional=True), actor_name="web",
        )
    elif action == "food_delete":
        name = normalize_food(_text(data.get("name"), "a food name"))
        if not db.web_food_delete(0, user_id, _LOCAL, name, actor_name="web"):
            raise ValueError("Food not found.")
    elif action == "recipe":
        display = _text(data.get("display"), "a meal name")
        items = parse_meal_items(_text(data.get("text"), "a list of foods", 1000))
        if not items:
            raise ValueError("Enter up to 12 saved foods, separated by commas.")
        for _, name in items:
            if not db.calorie_food_get(0, user_id, name):
                raise ValueError(f"Save {name} as a food first.")
        db.calorie_meal_set(user_id, normalize_food(display), display, items)
    elif action == "recipe_delete":
        name = normalize_food(_text(data.get("name"), "a meal name"))
        if not db.calorie_meal_remove(user_id, name):
            raise ValueError("Meal not found.")
    else:
        raise ValueError("Unknown training or nutrition action.")
