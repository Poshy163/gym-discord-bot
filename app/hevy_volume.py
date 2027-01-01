"""Owner-enabled scale estimates. Only the workout total crosses into a feed card."""
from __future__ import annotations

import sqlite3

from . import db as storage
from . import hevy_client

_SETTING = "hevy_scale_volume_v1"


def _link(conn, uid):
    # Bind consent to a specific link. A re-link may point at another account.
    return conn.execute("""
        SELECT a.linked_at, CAST(a.user_id AS TEXT) || '/' || a.linked_at, opt.value
        FROM hevy_account a JOIN app_meta owner
          ON owner.key='personal_owner_v1' AND owner.value=CAST(a.user_id AS TEXT)
        LEFT JOIN app_meta opt ON opt.key=?
        WHERE a.user_id=? AND a.user_id>0
    """, (_SETTING, uid)).fetchone()


def preference(conn, uid) -> bool | None:
    """None means there is no personal Hevy link to configure."""
    link = _link(conn, uid)
    return link[1] == link[2] if link else None


def configure(db, uid, enabled: bool) -> None:
    if type(enabled) is not bool:
        raise ValueError("Choose whether to use the scale for volume.")
    with db._conn() as conn:
        link = _link(conn, uid)
        if not link:
            raise ValueError("Link your own Hevy account first.")
        if enabled:
            conn.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)",
                         (_SETTING, link[1]))
        else:
            conn.execute("DELETE FROM app_meta WHERE key=?", (_SETTING,))


def with_scale(conn, uid, workout, summary, *, start_time, templates=None, linked_at=None):
    """Resolve missing bodyweight only for this owner and this workout start.

    Keep per-exercise breakdowns, PRs, cache entries and stored detail rows
    independent of the scale. In particular, publishing a breakdown of
    effective loads would disclose more than the requested session total.
    """
    if summary.get("volume_source") != "partial" or not start_time:
        return summary
    link = _link(conn, uid)
    if not link or link[1] != link[2] or (linked_at is not None and linked_at != link[0]):
        return summary
    kg = storage.hevy_scale_weight(conn, uid, start_time)
    if kg is None:
        return summary
    estimate = hevy_client.summarize_workout(workout, templates, bodyweight_kg=kg)
    if estimate["volume_source"] != "sets":
        return summary  # Missing assistance or an unknown exercise is still incomplete.
    return dict(summary, volume_kg=estimate["volume_kg"], has_lifts=estimate["has_lifts"],
                volume_source="scale")


def for_feed(db, row, workout, summary, templates):
    """Recheck the active link and preference just before preparing a new post."""
    if summary.get("volume_source") != "partial":
        return summary
    try:
        with db._read_snapshot() as conn:
            return with_scale(conn, row["user_id"], workout, summary, templates=templates,
                              linked_at=row["linked_at"], start_time=workout.get("start_time"))
    except sqlite3.Error:
        # Scale history is optional. Never retry a workout or expose query data
        # just because the local lookup failed.
        return summary
