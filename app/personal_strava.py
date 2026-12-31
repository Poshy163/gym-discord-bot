"""Owner-only, on-demand Strava workout summaries for the local dashboard."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta

from . import config, secretbox
from . import strava_client as strava
from .db import Database, _parse_iso
from .settings_service import SettingsService

# One dashboard owner. Two simultaneous refreshes can invalidate a rotating
# refresh token. Reject the second click instead of queueing more API calls.
_sync_lock = asyncio.Lock()


def _key(uid: int) -> str:
    return f"personal_strava_v1:{uid}"


def _summary(title, activity, started_at, duration, distance) -> dict:
    if type(distance) not in (int, float) or not 0 <= distance < math.inf:
        distance = None
    return {
        "title": title[:256] if isinstance(title, str) and title else "Workout",
        "activity": activity[:64] if isinstance(activity, str) and activity else "Workout",
        "started_at": started_at if isinstance(started_at, str) else None,
        "duration_s": max(0, duration) if type(duration) is int else 0,
        "distance_m": distance,
    }


def _activity_id(value) -> str | None:
    """Match decimal IDs exactly, without rounding large numbers via floats."""
    if type(value) not in (str, int):
        return None
    text = str(value)
    if text.isascii() and text.isdecimal():
        return text.lstrip("0") or None
    return None


def _workouts(db: Database, uid: int, cached: list) -> list[dict]:
    workouts = []
    by_id = {}
    for item in cached:
        if not isinstance(item, dict):
            continue
        # Older snapshots have no activity IDs. Preserve them without guessing
        # that two workouts with similar names or start times must be the same.
        activity_id = _activity_id(item.get("strava_activity_id"))
        if activity_id in by_id:
            continue
        summary = _summary(item.get("title"), item.get("activity"), item.get("started_at"),
                           item.get("duration_s"), item.get("distance_m"))
        elapsed = item.get("elapsed_time_s")
        if type(elapsed) is int and elapsed > 0:
            summary["elapsed_time_s"] = elapsed
        if activity_id:
            by_id[activity_id] = summary
        workouts.append(summary)

    # The account snapshot is a rolling window. Include all linked local
    # history, including sessions outside the 100-row cardio picker limit.
    with db._conn() as conn:
        sessions = conn.execute("""
            SELECT id, logged_at, strava_activity_id, strava_name, strava_sport_type,
                   strava_moving_time_s, strava_distance_m
            FROM cardio_sessions WHERE user_id=? AND strava_activity_id IS NOT NULL
        """, (uid,)).fetchall()
    for session in sessions:
        summary = by_id.get(_activity_id(session["strava_activity_id"]))
        local = _summary(session["strava_name"], session["strava_sport_type"],
                         session["logged_at"], session["strava_moving_time_s"],
                         session["strava_distance_m"])
        if summary is None:
            summary = local
            workouts.append(summary)
        else:
            summary["started_at"] = summary["started_at"] or local["started_at"]
            summary["duration_s"] = summary["duration_s"] or local["duration_s"]
            if summary["distance_m"] is None:
                summary["distance_m"] = local["distance_m"]
        # Only expose the journal's own session key for matching the cardio log.
        summary["cardio_session_id"] = session["id"]

    oldest = datetime.min.replace(tzinfo=UTC)
    workouts.sort(key=lambda w: _parse_iso(w["started_at"]) or oldest, reverse=True)
    return workouts


def status(db: Database, uid: int) -> dict:
    """Read only from SQLite. A new link never inherits an old link's cache."""
    row = db.get_strava_account(uid)
    if not row:
        return {"linked": False, "workouts": [], "last_synced_at": None}
    try:
        data = json.loads(db.meta_get(_key(uid)) or "{}")
    except ValueError:
        data = {}
    if (isinstance(data, dict) and data.get("linked_at") == row["linked_at"]
            and isinstance(data.get("workouts"), list) and data.get("last_synced_at")):
        cached, last_sync = data["workouts"], data["last_synced_at"]
    else:
        cached, last_sync = [], None
    return {"linked": True, "workouts": _workouts(db, uid, cached),
            "last_synced_at": last_sync}


def _check_link(db: Database, row) -> None:
    current = db.get_strava_account(row["user_id"])
    if not current or current["linked_at"] != row["linked_at"]:
        raise ValueError("The linked Strava account changed. Try again.")


def _access_token(db: Database, row, cfg: config.Config) -> str:
    key = cfg["STRAVA_FERNET_KEY"] or cfg["REVO_FERNET_KEY"]
    try:
        box = secretbox.SecretBox(key.encode(), None)
        tokens = strava.TokenSet(
            box.open_secret(row["access_token_enc"]),
            box.open_secret(row["refresh_token_enc"]),
            row["expires_at"],
        )
    except (ValueError, secretbox.SecretBoxUnavailable):
        raise ValueError("Check the encryption key for the linked Strava account.") from None
    if not tokens.is_expired():
        return tokens.access_token

    credentials = strava.StravaConfig(
        client_id=cfg["STRAVA_CLIENT_ID"], client_secret=cfg["STRAVA_CLIENT_SECRET"],
        redirect_uri="", webhook_callback_url="", verify_token="",
    )
    if not credentials.configured:
        raise ValueError("Set the Strava client ID and secret to refresh this account.")
    try:
        fresh = strava.refresh_tokens(credentials, tokens.refresh_token)
    except (strava.StravaAuthError, strava.StravaUnavailable, OSError, ValueError, TypeError):
        # The client can include the full token response in its exception.
        raise ValueError("Could not refresh Strava access. Check the linked account.") from None
    _check_link(db, row)
    # Persist the rotated pair even if fetching workouts fails afterwards.
    db.update_strava_tokens(
        row["user_id"], box.seal(fresh.access_token)[0], box.seal(fresh.refresh_token)[0],
        fresh.expires_at,
    )
    return fresh.access_token


def _read_error(exc: Exception) -> str:
    """Only report known states. Error text and request URLs can contain secrets."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
    # get_activities_since converts only HTTP 401 to a status-less StravaAuthError.
    if status == 401 or (status is None and isinstance(exc, strava.StravaAuthError)):
        return "Strava rejected this account’s access token (401). Check the linked account."
    if status == 429:
        return "Strava’s request limit was reached (429). Try syncing again later."
    if status == 403:
        try:
            payload = response.json()
        except (ValueError, TypeError, AttributeError, RecursionError):
            payload = None
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if isinstance(errors, list) and any(
            isinstance(item, dict) and item.get("resource") == "Application"
            and item.get("field") == "Status" and item.get("code") == "Inactive"
            for item in errors
        ):
            return "Strava reports that the API application is inactive (403). Check its status in Strava API settings."
        return "Strava denied access to workouts (403). Check application and account permissions."
    return "Could not read Strava workouts. Try again later."


def _fetch(db: Database, cfg: config.Config, uid: int) -> int:
    row = db.get_strava_account(uid)
    if not row:
        raise ValueError("This profile has no linked Strava account.")
    if cfg["STRAVA_DISABLED"]:
        raise ValueError("Strava is disabled in settings.")
    token = _access_token(db, row, cfg)
    after = datetime.now(UTC) - timedelta(days=90)
    try:
        activities = strava.get_activities_since(
            token, int(after.timestamp()), per_page=100, api_base=cfg["STRAVA_API_BASE"],
        )
    except (strava.StravaAuthError, strava.StravaUnavailable, OSError, ValueError,
            TypeError, OverflowError, AttributeError) as exc:
        raise ValueError(_read_error(exc)) from None
    # Include private activities only when the existing token already grants
    # access to them. Never request broader permissions or publish any summary.
    workouts = []
    for a in activities:
        if row["athlete_id"] is not None and a.athlete_id not in (None, row["athlete_id"]):
            continue
        summary = _summary(a.name, a.sport_type, a.start_date or a.start_date_local,
                           a.moving_time_s or a.elapsed_time_s, a.distance_m)
        summary["strava_activity_id"] = _activity_id(a.id)
        if a.elapsed_time_s > 0:
            summary["elapsed_time_s"] = a.elapsed_time_s
        workouts.append(summary)
    _check_link(db, row)
    db.meta_set(_key(uid), json.dumps({
        "linked_at": row["linked_at"],
        "last_synced_at": datetime.now(UTC).isoformat(),
        "workouts": workouts,
    }, allow_nan=False))
    return len(workouts)


async def sync(db: Database, settings: SettingsService | None, uid: int) -> int:
    """Replace the local snapshot only after a successful request by the owner."""
    if _sync_lock.locked():
        raise ValueError("A Strava refresh is already in progress.")
    async with _sync_lock:
        cfg = settings.current() if settings else config.load()
        work = asyncio.create_task(asyncio.to_thread(_fetch, db, cfg, uid))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # Complete any token rotation before releasing the lock or closing SQLite.
            await work
            raise
