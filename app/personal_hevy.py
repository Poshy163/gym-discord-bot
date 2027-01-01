"""Bridge overview and private, owner-scoped Hevy training history."""
from __future__ import annotations

import json
from hashlib import sha256
from itertools import groupby

from . import hevy_client, hevy_details, hevy_stats, hevy_volume
from .db import Database, _parse_iso

RECENT = 50


def _history(conn, uid):
    # The recent stats cache rolls over. Prefer the owner's saved workout
    # for long-term matching. Never send the set payload with /api/me.
    return conn.execute("""
        WITH legacy AS (
            SELECT julianday(logged_at) AS stamp, count(*) AS n FROM lifts
            WHERE user_id=:owner AND hevy_workout_id IS NULL AND raw LIKE 'hevy:%'
            GROUP BY stamp
        )
        SELECT h.workout_id, h.title, h.started_at, h.lifts_linked,
               coalesce(d.duration_s, s.duration_seconds) AS duration_s,
               coalesce(d.set_count, s.set_count) AS set_count,
               CASE WHEN h.lifts_linked IS NULL AND legacy.n IS NOT NULL
                   AND NOT EXISTS (
                       SELECT 1 FROM hevy_imported other WHERE other.user_id=h.user_id
                       AND other.workout_id<>h.workout_id AND julianday(other.started_at)=legacy.stamp
                   ) THEN legacy.n END AS same_time_lifts
        FROM hevy_imported h LEFT JOIN legacy ON legacy.stamp=julianday(h.started_at)
        LEFT JOIN hevy_workout_details d ON d.user_id=h.user_id AND d.workout_id=h.workout_id
            AND d.updated_at IS h.updated_at AND d.payload IS NOT NULL
        LEFT JOIN hevy_workout_stats s ON s.user_id=h.user_id AND s.workout_id=h.workout_id
        WHERE h.user_id=:owner AND h.retracted_at IS NULL AND h.started_at IS NOT NULL
        ORDER BY h.started_at DESC
    """, {"owner": uid})


def _detail_key(uid, wid):
    # A stable reference across sorting, refreshes and edits. Authentication
    # and the owner filter are enforced independently of this public handle.
    return sha256(f"{uid}:{wid}".encode()).hexdigest()[:32]


def history(conn, uid: int) -> list[dict]:
    result = []
    for row in _history(conn, uid):
        item = dict(row)
        item["detail_key"] = _detail_key(uid, item.pop("workout_id"))
        result.append(item)
    return result


def _saved_lifts(conn, uid, row):
    """Recover older imports without attaching same-time manual or unrelated sets."""
    fields = "SELECT equipment, raw, weight_kg, bodyweight_add, hevy_assisted, reps FROM lifts WHERE user_id=?"
    if row["same_time_lifts"]:
        source = "legacy"
        rows = conn.execute(fields + """
            AND hevy_workout_id IS NULL AND raw LIKE 'hevy:%'
            AND julianday(logged_at)=julianday(?) ORDER BY id
        """, (uid, row["started_at"]))
    else:
        source = "linked"
        rows = conn.execute(fields + " AND hevy_workout_id=? ORDER BY id", (uid, row["workout_id"]))

    def exercise(lift):
        raw = lift["raw"] or ""
        title = raw[5:].strip() if raw[:5].casefold() == "hevy:" else ""
        kind = "bodyweight_assisted" if lift["hevy_assisted"] else (
            "bodyweight_weighted" if lift["bodyweight_add"] else None)
        return title or lift["equipment"], kind

    # Contiguous blocks only. Two visits to the same exercise must not
    # silently move intervening sets to the end of the workout.
    exercises = []
    for (name, kind), block in groupby(rows, key=exercise):
        exercises.append({
            "title": name, "kind": kind,
            "superset_id": None, "notes": None, "rest_seconds": None,
            "sets": [{"type": None, "weight_kg": s["weight_kg"], "reps": s["reps"],
                      "rpe": None, "duration_seconds": None, "distance_meters": None,
                      "custom_metric": None} for s in block],
        })
    return {"source": source if exercises else "missing", "description": None,
            "exercises": exercises}


def _volume(conn, uid, data, started_at, *, compare=False):
    summary = hevy_client.summarize_workout(data)
    if not data.get("missing_start"):
        summary = hevy_volume.with_scale(conn, uid, data, summary, start_time=started_at)
    confirmed = data.get("confirmed_volume_kg")
    if confirmed is not None:
        result = {"volume_kg": confirmed, "volume_source": "manual"}
        if compare and summary["volume_source"] == "scale":
            result["scale_estimate_kg"] = summary["volume_kg"]
        return result
    return {k: summary[k] for k in ("volume_kg", "volume_source")}


def _version(key, stamp, data):
    # A second tab or a concurrently applied Hevy edit must not be overwritten.
    return sha256(json.dumps([key, stamp, data], sort_keys=True).encode()).hexdigest()


def _workout(conn, uid, key, *, change=None):
    row = next((r for r in _history(conn, uid) if _detail_key(uid, r["workout_id"]) == key), None)
    if row is None:
        return None
    wid = row["workout_id"]
    data = hevy_details.read(conn, uid, wid)
    if data is None:
        if change is not None:
            return None
        data = _saved_lifts(conn, uid, row)
    else:
        stamp = conn.execute("""
            SELECT updated_at FROM hevy_workout_details WHERE user_id=? AND workout_id=?
        """, (uid, wid)).fetchone()[0]
        if change is not None:
            version, kg = change
            if version != _version(key, stamp, data):
                raise ValueError("Workout changed. Reopen it before saving a total.")
            if kg is None:
                data.pop("confirmed_volume_kg", None)
            else:
                data["confirmed_volume_kg"] = kg
            conn.execute("""
                UPDATE hevy_workout_details SET payload=? WHERE user_id=? AND workout_id=?
            """, (json.dumps(data, allow_nan=False, separators=(",", ":")), uid, wid))
        data = {**data, **_volume(conn, uid, data, row["started_at"], compare=True), "source": "hevy",
                "volume_version": _version(key, stamp, data)}
        data.pop("confirmed_volume_kg", None)
        data.pop("missing_start", None)
    return {**data, "title": row["title"], "started_at": row["started_at"],
            "duration_s": row["duration_s"]}


def workout(db: Database, uid: int, key: str) -> dict | None:
    """Read one workout and its sets locally from a single consistent snapshot."""
    if len(key) != 32:
        return None
    with db._read_snapshot() as conn:
        return _workout(conn, uid, key)


def set_volume(db: Database, uid: int, key: str, version: str, kg) -> dict | None:
    """Keep a confirmed total private and independent of the Discord summary."""
    if len(key) != 32:
        return None
    if kg is not None and (type(kg) not in (int, float) or not 0 <= kg <= 999_999_999.9
                           or round(kg, 1) != kg):
        raise ValueError("Enter kilograms with up to one decimal place.")
    with db._conn() as conn:
        return _workout(conn, uid, key, change=(version, kg))


def _label(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split())[:160] or None


def _stamp(value: str | None) -> str | None:
    stamp = _parse_iso(value)
    return stamp.isoformat() if stamp else None


def _accounts(conn, uid: int, issues: dict[int, str]) -> list[dict]:
    # Only the presence flag leaves SQLite. It says nothing about whether
    # Hevy still accepts a previously saved key.
    accounts = []
    for row in conn.execute("""
        SELECT a.user_id, a.hevy_username, a.linked_at, a.last_synced_at,
               CASE WHEN length(trim(a.api_key_enc)) > 0 THEN 1 ELSE 0 END AS key_saved,
               m.display_name, m.username, count(h.workout_id) AS workouts,
               max(h.imported_at) AS last_imported_at
        FROM hevy_account a
        LEFT JOIN members m ON m.guild_id=a.guild_id AND m.user_id=a.user_id
        LEFT JOIN hevy_imported h ON h.user_id=a.user_id AND h.retracted_at IS NULL
        WHERE a.user_id > 0
        GROUP BY a.user_id
        ORDER BY a.user_id=? DESC, a.linked_at DESC, a.user_id
    """, (uid,)):
        user = str(row["user_id"])
        hevy = _label(row["hevy_username"])
        name = _label(row["display_name"]) or _label(row["username"]) or hevy
        accounts.append({
            "user_id": user, "owner": row["user_id"] == uid,
            "name": name or f"Discord user {user}", "hevy_username": hevy,
            "key_saved": bool(row["key_saved"]), "linked_at": _stamp(row["linked_at"]),
            "sync_issue": issues.get(row["user_id"]),
            "last_synced_at": _stamp(row["last_synced_at"]),
            "last_imported_at": _stamp(row["last_imported_at"]),
            "workouts": row["workouts"],
        })
    return accounts


def _imports(conn, uid: int, tracking: bool) -> list[dict]:
    shared = (f"EXISTS (SELECT 1 FROM hevy_feed_post p WHERE {hevy_stats.SHARED_WORKOUT})"
              if tracking else "0")
    imports = []
    owner = conn.execute("SELECT value FROM app_meta WHERE key='personal_owner_v1'").fetchone()
    for row in conn.execute(f"""
        WITH recent AS (
            SELECT h.rowid AS id, h.user_id, h.workout_id, h.imported_at, h.updated_at
            FROM hevy_imported h JOIN hevy_account a USING (user_id)
            WHERE a.user_id > 0 AND h.retracted_at IS NULL
            ORDER BY h.imported_at DESC, h.rowid DESC LIMIT ?
        )
        SELECT h.user_id, h.imported_at, details.workout_id, details.title,
               details.started_at, details.lifts_linked
        FROM recent h LEFT JOIN hevy_imported details
          ON details.rowid=h.id AND (h.user_id=? OR {shared})
        ORDER BY h.imported_at DESC, h.id DESC
    """, (RECENT, uid)):
        visible = row["workout_id"] is not None
        stats = hevy_stats.read(conn, row["user_id"], row["workout_id"]) if visible else None
        # Old cached totals counted assistance as load. Recalculate only for
        # the owner from their current snapshot, even after stats roll over.
        if visible and row["user_id"] == uid and owner and owner[0] == str(uid):
            detail = hevy_details.read(conn, uid, row["workout_id"])
            if detail is not None:
                stats = {**(stats or {}), **_volume(conn, uid, detail, row["started_at"])}
        imports.append({
            "user_id": str(row["user_id"]), "imported_at": _stamp(row["imported_at"]),
            "title": _label(row["title"]) if visible else "Imported workout",
            "started_at": _stamp(row["started_at"]), "lifts_linked": row["lifts_linked"],
            "stats": stats,
        })
    return imports


def _posts(conn, uid: int) -> list[dict]:
    posts = []
    for row in conn.execute(f"""
        SELECT p.user_id, p.kind, p.status, p.at, p.guild_id, p.channel_id, p.message_id,
               CASE WHEN p.user_id=? OR ({hevy_stats.SHARED_WORKOUT}) THEN h.title END AS title
        FROM hevy_feed_post p JOIN hevy_account a ON a.user_id=p.user_id
        LEFT JOIN hevy_imported h ON h.user_id=p.user_id AND h.workout_id=p.workout_id
                                  AND h.retracted_at IS NULL
        WHERE a.user_id > 0
        ORDER BY p.at DESC, p.id DESC LIMIT ?
    """, (uid, RECENT)):
        # Use the recorded destination even if the configured channel changed.
        guild, channel, message = (
            str(row[key]) if type(row[key]) is int and row[key] > 0 else None
            for key in ("guild_id", "channel_id", "message_id")
        )
        url = None
        if row["status"] == "sent" and guild and channel and message:
            url = f"https://discord.com/channels/{guild}/{channel}/{message}"
        posts.append({
            "user_id": str(row["user_id"]), "kind": row["kind"], "status": row["status"],
            "at": _stamp(row["at"]), "title": _label(row["title"]),
            "channel_id": channel, "url": url,
        })
    return posts


def overview(db: Database, uid: int) -> dict:
    """Report active links, recent imports and independently recorded deliveries."""
    with db._read_snapshot() as conn:
        tables = {name for name, in conn.execute("""
            SELECT name FROM sqlite_master WHERE type='table'
            AND name IN ('hevy_feed_post', 'hevy_sync_issue')
        """)}
        tracking = "hevy_feed_post" in tables
        issues = (dict(conn.execute("SELECT user_id, code FROM hevy_sync_issue"))
                  if "hevy_sync_issue" in tables else {})
        setting = hevy_volume.preference(conn, uid)
        return {
            "scale_volume_available": setting is not None, "scale_volume": bool(setting),
            "accounts": _accounts(conn, uid, issues), "imports": _imports(conn, uid, tracking),
            "posts": _posts(conn, uid) if tracking else [], "tracking": tracking,
        }
