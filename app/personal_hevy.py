"""Read-only Hevy bridge overview for the authenticated dashboard owner."""
from __future__ import annotations

from . import hevy_stats
from .db import Database, _parse_iso

RECENT = 50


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
        imports.append({
            "user_id": str(row["user_id"]), "imported_at": _stamp(row["imported_at"]),
            "title": _label(row["title"]) if visible else "Imported workout",
            "started_at": _stamp(row["started_at"]), "lifts_linked": row["lifts_linked"],
            "stats": hevy_stats.read(conn, row["user_id"], row["workout_id"]) if visible else None,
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
        return {
            "accounts": _accounts(conn, uid, issues), "imports": _imports(conn, uid, tracking),
            "posts": _posts(conn, uid) if tracking else [], "tracking": tracking,
        }
