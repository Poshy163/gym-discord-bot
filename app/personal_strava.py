"""Owner-only, on-demand Strava workout summaries for the local dashboard."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone

from . import config, secretbox
from . import strava_client as strava
from .db import Database
from .settings_service import SettingsService

# One dashboard owner. Two simultaneous refreshes can invalidate a rotating
# refresh token. Reject the second click instead of queueing more API calls.
_sync_lock = asyncio.Lock()


def _key(uid: int) -> str:
    return f"personal_strava_v1:{uid}"


def _summary(title, activity, started_at, duration, distance) -> dict:
    return {
        "title": (title or "Workout")[:256],
        "activity": (activity or "Workout")[:64],
        "started_at": started_at,
        "duration_s": max(0, duration or 0),
        "distance_m": max(0, distance) if distance and math.isfinite(distance) else 0,
    }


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
        return {"linked": True, "workouts": data["workouts"],
                "last_synced_at": data["last_synced_at"]}
    # Some installations have previously attached a Strava workout to a
    # local cardio log. Show those summaries until the first manual refresh.
    workouts = [
        _summary(r["strava_name"], r["strava_sport_type"], r["logged_at"],
                 r["strava_moving_time_s"], r["strava_distance_m"])
        for r in db.cardio_strava_session_list(uid, limit=100)
    ]
    return {"linked": True, "workouts": workouts, "last_synced_at": None}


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


def _fetch(db: Database, cfg: config.Config, uid: int) -> int:
    row = db.get_strava_account(uid)
    if not row:
        raise ValueError("This profile has no linked Strava account.")
    if cfg["STRAVA_DISABLED"]:
        raise ValueError("Strava is disabled in settings.")
    token = _access_token(db, row, cfg)
    after = datetime.now(timezone.utc) - timedelta(days=90)
    try:
        activities = strava.get_activities_since(
            token, int(after.timestamp()), per_page=100, api_base=cfg["STRAVA_API_BASE"],
        )
    except (strava.StravaAuthError, strava.StravaUnavailable, OSError, ValueError,
            TypeError, OverflowError, AttributeError):
        raise ValueError("Could not read Strava workouts. Try again later.") from None
    # Include private activities only when the existing token already grants
    # access to them. Never request broader permissions or publish any summary.
    workouts = [
        _summary(a.name, a.sport_type, a.start_date or a.start_date_local,
                 a.moving_time_s or a.elapsed_time_s, a.distance_m)
        for a in activities
        if row["athlete_id"] is None or a.athlete_id in (None, row["athlete_id"])
    ]
    _check_link(db, row)
    db.meta_set(_key(uid), json.dumps({
        "linked_at": row["linked_at"],
        "last_synced_at": datetime.now(timezone.utc).isoformat(),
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
