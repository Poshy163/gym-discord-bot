"""One private profile backed by the original SQLite records.

The old user ID remains a storage key. Only first-time setup can select one,
and new installations use a reserved local key outside the Discord ID space.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from . import ha_client, personal_apple, personal_fitness, personal_health, tdee
from .db import Database

OWNER = "personal_owner_v1"
LOCAL = -1


def owner_id(db: Database) -> int | None:
    value = db.meta_get(OWNER)
    return int(value) if value else None


def candidates(db: Database) -> list[dict]:
    """Offer legacy profiles only before the first binding, without any measurements."""
    if owner_id(db) is not None:
        return []
    with db._conn() as c:
        rows = c.execute("""
            WITH profiles AS (
                SELECT user_id FROM bodyweights UNION SELECT user_id FROM ha_account
                UNION SELECT user_id FROM ha_server UNION SELECT user_id FROM hevy_account
                UNION SELECT user_id FROM lifts UNION SELECT user_id FROM calorie_entries
                UNION SELECT user_id FROM protein_entries UNION SELECT user_id FROM goals
                UNION SELECT user_id FROM cardio_sessions UNION SELECT user_id FROM bodyweight_goals
                UNION SELECT user_id FROM nutrition_targets UNION SELECT user_id FROM strava_account
                UNION SELECT user_id FROM calorie_meals UNION SELECT user_id FROM cardio_programs
                UNION SELECT user_id FROM apple_health_workout UNION SELECT user_id FROM calorie_foods
            )
            SELECT p.user_id, COALESCE(n.nickname,
                (SELECT display_name FROM members m WHERE m.user_id=p.user_id
                 ORDER BY updated_at DESC LIMIT 1), h.hevy_username, a.friendly_name,
                (SELECT username FROM lifts l WHERE l.user_id=p.user_id LIMIT 1)) AS label,
                a.user_id IS NOT NULL AS scale
            FROM profiles p LEFT JOIN user_nicknames n USING(user_id)
            LEFT JOIN hevy_account h USING(user_id) LEFT JOIN ha_account a USING(user_id)
            WHERE p.user_id > 0 ORDER BY scale DESC, label
        """).fetchall()
    return [{"key": str(r["user_id"]), "name": r["label"] or "Profile",
             "scale": bool(r["scale"])} for r in rows]


def bind(db: Database, key: str) -> None:
    if owner_id(db) is not None:
        raise ValueError("This dashboard already has an owner.")
    if key != str(LOCAL) and key not in {p["key"] for p in candidates(db)}:
        raise ValueError("Choose a saved profile or create a new one.")
    with db._conn() as c:
        if not c.execute("INSERT OR IGNORE INTO app_meta (key, value) VALUES (?, ?)",
                         (OWNER, key)).rowcount:
            raise ValueError("This dashboard already has an owner.")


def profile_name(db: Database, uid: int) -> str:
    with db._conn() as c:
        row = c.execute("""
            SELECT COALESCE(
                (SELECT value FROM app_meta WHERE key='personal_name'),
                (SELECT nickname FROM user_nicknames WHERE user_id=?),
                (SELECT display_name FROM members WHERE user_id=? ORDER BY updated_at DESC LIMIT 1),
                (SELECT hevy_username FROM hevy_account WHERE user_id=?), 'Me')
        """, (uid, uid, uid)).fetchone()
    return row[0] or "Me"


def _maintenance(rows, meals, tz):
    since = datetime.now(tz) - timedelta(days=30)
    weights = [(when, r["weight_kg"]) for r in rows
               if (when := datetime.fromisoformat(r["recorded_at"]).astimezone(tz)) >= since]
    intake = defaultdict(float)
    for meal in meals:
        if meal["kcal"] is not None:
            intake[datetime.fromisoformat(meal["logged_at"]).astimezone(tz).date()] += meal["kcal"]
    estimate, reason = tdee.estimate_tdee(weights, intake)
    return asdict(estimate) if estimate else {"reason": reason.split(" — log with")[0]}


def summary(db: Database, uid: int, tz) -> dict:
    fitness = personal_fitness.summary(db, uid, tz)
    goal = db.bodyweight_goal_get(uid)
    weights = [dict(row) for row in db.bodyweight_history(0, uid, limit=-1)]
    weights = personal_health.merge_weights(db, uid, weights)
    histories = db.body_metric_histories(uid, ha_client.METRICS_BY_KEY,
                                         limit_per_metric=len(weights))
    metrics = [{
        "key": m.key, "name": m.label, "unit": m.unit, "precision": m.precision,
        "points": [[r["recorded_at"], r["value"]] for r in histories.get(m.key, [])],
    } for m in ha_client.METRICS if m.key != "weight"]
    hevy = db.hevy_get(uid)
    with db._conn() as c:
        # Legacy lifts have a Hevy marker but no workout ID. Report a
        # same-time count only for a unique start, never as a durable link.
        workouts = [dict(row) for row in c.execute("""
            WITH legacy AS (
                SELECT julianday(logged_at) AS stamp, count(*) AS n FROM lifts
                WHERE user_id=:owner AND hevy_workout_id IS NULL AND raw LIKE 'hevy:%'
                GROUP BY stamp
            )
            SELECT h.title, h.started_at, h.lifts_linked, s.duration_seconds AS duration_s,
                   CASE WHEN h.lifts_linked IS NULL AND legacy.n IS NOT NULL
                       AND NOT EXISTS (
                           SELECT 1 FROM hevy_imported other WHERE other.user_id=h.user_id
                           AND other.workout_id<>h.workout_id AND julianday(other.started_at)=legacy.stamp
                       ) THEN legacy.n END AS same_time_lifts
            FROM hevy_imported h LEFT JOIN legacy ON legacy.stamp=julianday(h.started_at)
            LEFT JOIN hevy_workout_stats s ON s.user_id=h.user_id AND s.workout_id=h.workout_id
            WHERE h.user_id=:owner AND h.retracted_at IS NULL AND h.started_at IS NOT NULL
            ORDER BY h.started_at DESC
        """, {"owner": uid})]
        apple = []
        for row in c.execute("""
            SELECT w.activity, w.started_at, w.ended_at, w.duration_s, w.distance_m,
                   w.active_kcal, w.avg_heart_rate, w.source_name, r.route_id,
                   (SELECT max(p.max_heart_rate) FROM apple_health_phone_id p
                    WHERE p.user_id=w.user_id AND p.workout_id=w.workout_id) AS max_heart_rate
            FROM apple_health_workout w
            LEFT JOIN apple_health_route r USING (user_id, workout_id)
            WHERE w.user_id=? ORDER BY w.started_at DESC, w.received_at
        """, (uid,)):
            item = dict(row)
            item["has_route"] = item["route_id"] is not None
            if not item["has_route"]:
                del item["route_id"]
            if item["max_heart_rate"] is None:
                del item["max_heart_rate"]
            apple.append(item)
    return {
        **fitness, "name": profile_name(db, uid), "timezone": str(tz),
        "weights": weights, "metrics": metrics,
        "goal": goal["target_kg"] if goal else None,
        "maintenance": _maintenance(weights, fitness["meals"], tz),
        "hevy": {"linked": bool(hevy), "workouts": workouts,
                 "last_synced_at": hevy["last_synced_at"] if hevy else None},
        "apple": personal_apple.merge_recordings(apple),
    }


def _number(value, maximum: float, label: str, *, zero=False) -> float:
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        n = math.nan
    if (isinstance(value, bool) or not math.isfinite(n)
            or n < 0 or (n == 0 and not zero) or n > maximum):
        raise ValueError(f"Enter a valid {label} up to {maximum:g}.")
    return n


def _timestamp(raw, tz) -> datetime:
    now = datetime.now(timezone.utc)
    if raw is None or raw == "":
        return now
    try:
        when = datetime.fromisoformat(raw)
        if not when.tzinfo:
            when = when.replace(tzinfo=tz)
        utc = when.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Enter a valid date and time.") from None
    if utc.year < 1900 or utc > now or utc.astimezone(when.tzinfo).replace(tzinfo=None) != when.replace(tzinfo=None):
        raise ValueError("Choose a valid time in the past or present.")
    return utc


def mutate(db: Database, uid: int, tz, data: dict, limit: float = 500) -> None:
    """Validate all fields before committing a manual measurement."""
    action = data.get("action")
    if not isinstance(action, str):
        raise ValueError("Choose an action.")
    if action == "rename":
        name = data.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
            raise ValueError("Enter a name of up to 50 characters.")
        db.meta_set("personal_name", name.strip())
        return
    if action == "weight_goal":
        if data.get("target_kg") in ("", None) and "target_kg" in data:
            db.bodyweight_goal_remove(uid)
        else:
            db.bodyweight_goal_set(uid, profile_name(db, uid),
                                   _number(data.get("target_kg"), limit or 10000, "goal in kg"))
        return
    if action not in ("weight", "weight_delete"):
        personal_fitness.mutate(db, uid, tz, data)
        return

    key = str(data.get("id", ""))
    if key and (not key.isdecimal() or len(key) > 18):
        raise ValueError("Invalid weigh-in.")
    if action == "weight_delete":
        if not key or not db.web_delete_bodyweight(0, int(key), "web", owner_id=uid):
            raise ValueError("Weigh-in not found.")
        return

    kg = _number(data.get("weight_kg"), limit or 10000, "weight in kg")
    extras = data.get("metrics", {})
    if not isinstance(extras, dict):
        raise ValueError("Invalid composition data.")
    values = {}
    for field, value in extras.items():
        metric = ha_client.METRICS_BY_KEY.get(field)
        if not metric or field == "weight":
            raise ValueError("Unknown scale measurement.")
        if value not in ("", None):
            maximum = {"pct": 100, "mass": limit or 10000}.get(metric.kind, 10000)
            values[field] = (_number(value, maximum, metric.label, zero=True), metric.unit)

    if key:
        # Preserve the exact scale timestamp and composition on corrections.
        db.correct_bodyweight(uid, int(key), kg)
        return
    when = _timestamp(data.get("recorded_at"), tz)
    if db.bodyweight_exists_at(uid, when):
        raise ValueError("A reading already exists at this time. Edit it instead.")
    latest = db.get_latest_bodyweight(0, uid)
    db.set_bodyweight(0, uid, kg, recorded_at=when,
                      update_protein_target=not latest or when >= datetime.fromisoformat(latest["recorded_at"]))
    if values:
        db.add_body_metrics(0, uid, values, recorded_at=when, source="manual")
