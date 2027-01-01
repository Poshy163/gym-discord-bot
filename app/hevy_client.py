"""Hevy (hevyapp.com) integration client.

Unlike Strava (OAuth + webhooks), Hevy exposes a simple **per-user API key** REST
API: the member generates a key in the Hevy app (Settings → API — requires Hevy
Pro) and the bot calls ``https://api.hevyapp.com/v1`` with an ``api-key`` header.
There's no push, so the bot **polls** each linked member's recent workouts and
both imports them as lifts and posts a feed embed.

The API key is stored **encrypted at rest** (Fernet) — the plaintext is never
persisted. This module is import-safe even when ``requests`` / ``cryptography``
aren't installed, so the bot still boots without the Hevy feature.

The HTTP calls are synchronous (``requests``); the bot runs them in an executor
so the event loop isn't blocked. The ``workout_to_lifts`` / ``summarize_workout``
mappers are pure (no network) and unit-tested.
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .aliases import canonicalize
from .parser import Lift

LOG = logging.getLogger("gym-bot.hevy")

API_BASE = "https://api.hevyapp.com/v1"
_TIMEOUT = 15

#: Attempts for a 429. Hevy rate-limits per key, and a single sync can burst a
#: dozen requests across workouts, templates, routines and edits. A short retry
#: avoids abandoning the whole sync on the first refusal.
_RATE_LIMIT_ATTEMPTS = 4

#: Seconds to wait before retrying a 429 when Hevy sends no ``Retry-After``,
#: doubling each attempt (2, 4, 8).
_RATE_LIMIT_BACKOFF = 2.0


class HevyError(Exception):
    """Generic Hevy API failure."""


class HevyUnavailable(HevyError):
    """Raised when an optional dependency (requests/cryptography) is missing."""


class HevyAuthError(HevyError):
    """Raised when Hevy rejects the API key (401/403)."""


class HevyNotFound(HevyError):
    """Raised on a 404 — the resource doesn't exist yet.

    Distinct from :class:`HevyError` because "no measurement for that date" is a
    normal, expected answer on the write-back path, not a failure."""


class HevyRateLimited(HevyError):
    """Raised on a 429. ``retry_after`` carries Hevy's own hint when it sent one."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HevyConflict(HevyError):
    """Raised on a 409 — the resource already exists.

    ``POST /body_measurements`` answers 409 when the account already has an entry
    for that date, which is the signal to switch from create to merge-and-update.
    """


# Optional deps — imported lazily so the bot can boot without them.
try:  # pragma: no cover - trivial import guard
    import requests  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    requests = None  # type: ignore[assignment]

try:  # pragma: no cover - trivial import guard
    from cryptography.fernet import Fernet, InvalidToken  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment]


def available() -> bool:
    """True when the optional ``requests`` dep is importable."""
    return requests is not None


# ---------------------------------------------------------------------------
# API-key encryption (mirrors the Strava/Revo Fernet scheme)
# ---------------------------------------------------------------------------

_FERNET_ENVS = ("HEVY_FERNET_KEY", "STRAVA_FERNET_KEY", "REVO_FERNET_KEY")


def _fernet() -> "Fernet":
    if Fernet is None:
        raise HevyUnavailable(
            "The 'cryptography' package is required to store Hevy API keys."
        )
    key = ""
    for env in _FERNET_ENVS:
        key = os.environ.get(env, "").strip()
        if key:
            break
    if not key:
        raise HevyUnavailable(
            "Set $HEVY_FERNET_KEY (or reuse $STRAVA_FERNET_KEY / $REVO_FERNET_KEY) "
            "to a Fernet key (generate one with `python -c 'from cryptography."
            "fernet import Fernet; print(Fernet.generate_key().decode())'`)."
        )
    try:
        return Fernet(key.encode())
    except Exception as exc:  # pragma: no cover - bad key shape
        raise HevyUnavailable(f"Invalid Fernet key: {exc}") from exc


def encrypt_key(plaintext: str) -> str:
    """Encrypt a Hevy API key for at-rest storage. Returns a urlsafe string."""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_key(token: str) -> str:
    """Inverse of :func:`encrypt_key`."""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError):
        raise HevyUnavailable("Stored Hevy API key is unreadable.") from None


def fernet_ready() -> bool:
    """True when a Fernet key is configured (so linking can store the key)."""
    if Fernet is None:
        return False
    return any(os.environ.get(env, "").strip() for env in _FERNET_ENVS)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _retry_after(resp: Any) -> float | None:
    """Seconds Hevy asked us to wait, from ``Retry-After``. Pure-ish helper."""
    raw = ""
    try:
        raw = (resp.headers or {}).get("Retry-After", "")
    except Exception:  # pragma: no cover - exotic response objects
        return None
    try:
        wait = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    # Ignore a nonsensical or punitive value rather than stalling a poll on it.
    return wait if 0 < wait <= 60 else None


def _request(
    api_key: str, method: str, path: str,
    params: dict | None = None, payload: dict | None = None,
) -> Any:
    """Single choke point for every Hevy call — auth header, timeout, status map.

    Every endpoint goes through here so the api-key header, the timeout and the
    status-code taxonomy are defined once. 404 and 409 get their own exceptions
    because the body-measurement write-back treats both as control flow rather
    than as errors (nothing recorded for that date yet / something already is).
    """
    if requests is None:
        raise HevyUnavailable("The 'requests' package is required for Hevy.")
    headers = {"api-key": api_key, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        resp = requests.request(
            method.upper(),
            f"{API_BASE}{path}",
            headers=headers,
            params=params or {},
            json=payload,
            timeout=_TIMEOUT,
            # The custom api-key header would survive a cross-origin redirect.
            allow_redirects=False,
        )
    except (requests.RequestException, UnicodeError):  # type: ignore[union-attr]
        # E.g. invalid-header errors can include the entire credential.
        raise HevyError("Hevy request failed.") from None
    if resp.status_code in (401, 403):
        raise HevyAuthError("Hevy rejected the API key (401/403).")
    if resp.status_code == 429:
        raise HevyRateLimited(
            "Hevy is rate-limiting this API key (429).", _retry_after(resp),
        )
    if resp.status_code == 404:
        raise HevyNotFound(f"Hevy has no resource at {path}.")
    if resp.status_code == 409:
        raise HevyConflict(f"Hevy already has a resource at {path}.")
    if resp.status_code >= 300:
        raise HevyError(f"Hevy API error {resp.status_code}.")
    if not (resp.text or "").strip():
        return {}  # 200 with an empty body (some writes answer this way)
    try:
        return resp.json()
    except ValueError as exc:
        raise HevyError("Hevy returned a non-JSON response.") from exc


def _request_retrying(
    api_key: str, method: str, path: str,
    params: dict | None = None, payload: dict | None = None,
) -> Any:
    """:func:`_request`, retrying a 429 with Hevy's own ``Retry-After``.

    Only 429 is retried. A timeout or a 5xx could mean the write landed and the
    response was lost, and body measurements are not idempotent enough to replay
    blindly — a rate-limit refusal is the one failure Hevy guarantees did
    nothing.
    """
    delay = _RATE_LIMIT_BACKOFF
    for attempt in range(_RATE_LIMIT_ATTEMPTS):
        try:
            return _request(api_key, method, path, params=params, payload=payload)
        except HevyRateLimited as exc:
            if attempt == _RATE_LIMIT_ATTEMPTS - 1:
                raise
            wait = exc.retry_after if exc.retry_after is not None else delay
            LOG.info(
                "Hevy: rate-limited on %s, retrying in %.1fs (attempt %d/%d)",
                path, wait, attempt + 1, _RATE_LIMIT_ATTEMPTS,
            )
            time.sleep(wait)
            delay *= 2
    raise HevyRateLimited("Hevy is rate-limiting this API key (429).")


def _get(api_key: str, path: str, params: dict | None = None) -> Any:
    return _request_retrying(api_key, "GET", path, params=params)


def verify_key(api_key: str) -> dict:
    """Validate an API key by fetching the workout count.

    Returns ``{"ok": True, "count": <int>}``. Raises :class:`HevyAuthError` if
    the key is rejected.
    """
    data = _get(api_key, "/workouts/count")
    count = _as_int(data.get("workout_count", data.get("count"))) if isinstance(data, dict) else None
    if count is None or count < 0:
        raise HevyError("Hevy returned an invalid workout count.")
    return {"ok": True, "count": count}


def fetch_workout_count(api_key: str) -> int | None:
    """How many workouts the account holds, or None if Hevy wouldn't say.

    Same endpoint as :func:`verify_key`, which raises on a bad key because that
    is the whole point of it there. Here the number is a garnish on the feed
    embed, so every failure — including a rejected key — degrades to None and
    the embed simply doesn't number the workout.

    Worth using in preference to counting the bot's own imports: this is the
    member's *lifetime* Hevy total, including everything they logged before the
    bot existed, which is the number they'd recognise.
    """
    try:
        data = _get(api_key, "/workouts/count")
    except HevyError:
        return None
    if not isinstance(data, dict):
        return None
    count = _as_int(data.get("workout_count", data.get("count")))
    return count if count is not None and count >= 0 else None


def fetch_workouts(api_key: str, page: int = 1, page_size: int = 10) -> list[dict]:
    """Most recent workouts (one page). Hevy returns newest-first."""
    return fetch_workouts_page(api_key, page, page_size)[0]


def fetch_workouts_page(
    api_key: str, page: int, page_size: int = 10,
) -> tuple[list[dict], int]:
    """One /workouts page **with** the total page count.

    :func:`fetch_workouts` throws page_count away, which is fine for the poll
    (it only ever wants the newest page) but the deep-history walk needs to
    know when to stop."""
    data = _get(api_key, "/workouts", {"page": page, "pageSize": page_size})
    workouts = data.get("workouts") if isinstance(data, dict) else data
    if not isinstance(workouts, list) or any(not isinstance(w, dict) or not w.get("id") for w in workouts):
        raise HevyError("Hevy returned an invalid workout page.")
    page_count = _as_int(data.get("page_count")) if isinstance(data, dict) else None
    return workouts, page_count or 0


def fetch_recent_workouts(api_key: str, limit: int = 50) -> list[dict]:
    """Most recent up to ``limit`` workouts, paging the API (newest-first).

    Hevy caps ``pageSize`` at 10 for ``/workouts``, so this walks pages until it
    has ``limit`` workouts or runs out. Used for the backfill on first link."""
    page_size = 10
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        batch = fetch_workouts(api_key, page=page, page_size=page_size)
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page_size:
            break  # last page
        page += 1
        if page > 50:  # hard safety cap (500 workouts) against a bad loop
            break
    return out[:limit]


def fetch_user_info(api_key: str) -> dict:
    """The account's Hevy profile — ``{"id", "name", "url"}``.

    Used to label the feed with the member's real Hevy handle and to link their
    public profile. The payload is wrapped in a ``data`` envelope, unlike every
    other endpoint."""
    data = _get(api_key, "/user/info")
    inner = data.get("data") if isinstance(data, dict) else None
    if not isinstance(inner, dict):
        inner = data if isinstance(data, dict) else {}
    return {
        "id": str(inner.get("id") or ""),
        "name": str(inner.get("name") or "").strip(),
        "url": str(inner.get("url") or "").strip(),
    }


def fetch_exercise_templates(api_key: str, limit: int = 500) -> list[dict]:
    """Every exercise template on the account (built-ins plus the user's customs).

    Templates carry the muscle group and equipment category that the workout
    payload itself omits — a workout only names the exercise. This endpoint
    allows ``pageSize=100`` (ten times the rest of the API), so the whole
    catalogue is a handful of calls."""
    page_size = 100
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        data = _get(
            api_key, "/exercise_templates",
            {"page": page, "pageSize": page_size},
        )
        batch = (
            data.get("exercise_templates", []) or []
            if isinstance(data, dict) else []
        )
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page_size:
            break  # last page
        page += 1
        if page > 20:  # hard safety cap (2000 templates) against a bad loop
            break
    return out[:limit]


def fetch_workout(api_key: str, workout_id: str) -> dict | None:
    """One workout's full detail, or None if Hevy no longer has it.

    None-for-404 like :func:`fetch_body_measurement`: on the events path a 404
    means the workout was deleted between the event and this fetch, which the
    caller treats as a retraction rather than an error."""
    try:
        data = _get(api_key, f"/workouts/{workout_id}")
    except HevyNotFound:
        return None
    workout = data.get("workout", data) if isinstance(data, dict) else None
    if not isinstance(workout, dict) or str(workout.get("id")) != workout_id:
        # Only a genuine 404 should mark a historical workout as withdrawn.
        raise HevyError("Hevy returned an invalid workout.")
    return workout


def fetch_workout_events(
    api_key: str, since: str, page: int = 1, page_size: int = 10,
) -> dict:
    """One page of GET /workouts/events. Newest-first, per the API docs."""
    data = _get(
        api_key, "/workouts/events",
        {"page": page, "pageSize": page_size, "since": since},
    )
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise HevyError("Hevy returned an invalid workout event page.")
    return data


def walk_workout_events(
    api_key: str, since: str, max_pages: int = 5,
) -> tuple[list[dict], bool]:
    """Up to ``max_pages`` of events since ``since``. Returns ``(events, capped)``.

    ``capped`` True means there was more than we read. Hevy orders events
    newest-to-oldest (the endpoint documents this), so a capped read holds the
    NEWEST events and the unread remainder is OLDER — the caller must therefore
    NOT advance its cursor past ``since`` on a capped read, or the unread events
    are skipped forever. Replaying them next poll is free: retraction is
    idempotent and an unchanged ``updated_at`` short-circuits a replace.
    """
    out: list[dict] = []
    page = 1
    while page <= max_pages:
        data = fetch_workout_events(api_key, since, page=page)
        batch = data.get("events") or []
        if not batch:
            return out, False
        out.extend(batch)
        page_count = data.get("page_count")
        if isinstance(page_count, int) and page >= page_count:
            return out, False
        page += 1
    return out, True


def parse_workout_event(event: dict) -> dict | None:
    """Normalise one event envelope. PURE — the guesswork is unit-testable.

    Returns ``{"kind", "workout_id", "workout", "at"}`` or None for a malformed
    event. Tolerant about spellings on purpose: this API names the same field
    ``superset_id`` in payloads and ``supersets_id`` in its spec, so the event
    envelope gets no benefit of the doubt."""
    if not isinstance(event, dict):
        return None
    kind = str(event.get("type") or "").strip().lower()
    if kind == "updated":
        workout = event.get("workout")
        if not isinstance(workout, dict):
            return None
        wid = str(workout.get("id") or "")
        if not wid:
            return None
        return {
            "kind": "updated", "workout_id": wid, "workout": workout,
            "at": workout.get("updated_at") or None,
        }
    if kind == "deleted":
        wid = str(event.get("id") or event.get("workout_id") or "")
        if not wid:
            return None
        return {
            "kind": "deleted", "workout_id": wid, "workout": None,
            "at": event.get("deleted_at") or None,
        }
    return None


def fetch_routines(api_key: str, limit: int = 100) -> list[dict]:
    """The account's workout routines (programmes), paged ten at a time."""
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        data = _get(api_key, "/routines", {"page": page, "pageSize": 10})
        batch = data.get("routines", []) or [] if isinstance(data, dict) else []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 10:
            break  # last page
        page += 1
        if page > 20:  # hard safety cap against a bad loop
            break
    return out[:limit]


def fetch_routine_folders(api_key: str, limit: int = 50) -> list[dict]:
    """The account's routine folders.

    Live quirk: the endpoint returns its list under the key ``"routines"``, not
    ``"routine_folders"`` as the OpenAPI spec documents (verified against a real
    account). Accept both so a future server-side fix doesn't break us."""
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        data = _get(api_key, "/routine_folders", {"page": page, "pageSize": 10})
        batch = []
        if isinstance(data, dict):
            batch = data.get("routine_folders") or data.get("routines") or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 10:
            break
        page += 1
        if page > 10:
            break
    return out[:limit]


def format_set_summary(details: list, max_sets: int = 6) -> str | None:
    """Human summary of an exercise's weighted sets.

    Uniform sets collapse ("2 sets of 30kg × 6"); differing ones read as the
    sequence they were done in ("100kg × 6 → 93kg × 6") because a bare
    "top 100kg" hides that the second set dropped — the reader can't tell a
    pyramid from a typo. Words over glyph-soup ("2×30kg×6" made members squint)
    but the arrow keeps a six-set pyramid on one line. Long pyramids are cut at
    ``max_sets`` with an ellipsis rather than summarised away.
    """
    pairs = [
        (float(d[0]), int(d[1]) if d[1] is not None else 0)
        for d in details or [] if d and float(d[0]) > 0
    ]
    if not pairs:
        return None

    def one(weight: float, reps: int) -> str:
        return f"{weight:g}kg × {reps}" if reps else f"{weight:g}kg"

    if len(set(pairs)) == 1 and len(pairs) > 1:
        weight, reps = pairs[0]
        return f"{len(pairs)} sets of {one(weight, reps)}"
    shown = " → ".join(one(w, r) for w, r in pairs[:max_sets])
    if len(pairs) > max_sets:
        shown += " → …"
    return shown


def fetch_routine(api_key: str, routine_id: str) -> dict | None:
    """One routine's full detail (exercises + target sets), or None on 404.

    The list endpoint carries the same payload, but pages ten at a time — a
    member with thirty routines would cost three calls to show one. The
    response wraps the routine in a ``{"routine": ...}`` envelope."""
    try:
        data = _get(api_key, f"/routines/{routine_id}")
    except HevyNotFound:
        return None
    if isinstance(data, dict):
        inner = data.get("routine")
        if isinstance(inner, dict):
            return inner
        if data.get("id"):
            return data
    return None


def _rest_seconds(exercise: dict) -> int | None:
    """One exercise's configured rest timer in seconds, or None when unset.

    Hevy hangs ``rest_seconds`` off the *exercise* in a routine payload. Logged
    workouts normally omit it (the app records target rest, not how long the
    member actually stood around), so set-level values are read as a fallback
    and the largest wins — that way a payload that moves the field onto the sets
    still yields a timer, and a lone zeroed warmup row can't mask a real one.
    """
    rest = _as_int(exercise.get("rest_seconds"))
    if rest is None:
        per_set = [
            _as_int(s.get("rest_seconds")) or 0
            for s in exercise.get("sets") or []
        ]
        rest = max(per_set) if per_set else None
    return rest if rest and rest > 0 else None


def routine_rest_index(routine: dict) -> dict[str, int]:
    """``{exercise key: rest seconds}`` for one raw routine payload.

    Keyed by exercise template id *and* by lower-cased title, because a workout
    summary is matched back against this by whichever of the two it kept — a
    custom exercise can reach the feed with no template id at all. Exercises
    with no timer are left out entirely, so a miss and a zero look the same to
    the caller (both mean "say nothing").
    """
    out: dict[str, int] = {}
    for ex in routine.get("exercises") or []:
        rest = _rest_seconds(ex)
        if not rest:
            continue
        tid = str(ex.get("exercise_template_id") or "")
        if tid:
            out[tid] = rest
        title = (ex.get("title") or "").strip().lower()
        if title:
            out.setdefault(title, rest)
    return out


def summarize_routine(routine: dict) -> dict:
    """A routine's planned exercises and target sets, for the detail embed.

    Same shape philosophy as :func:`summarize_workout`: pure, no network, one
    dict the renderer can walk. Template plumbing is dropped — the embed answers
    "what am I lifting" — but the rest timer is kept, because "how long do I sit
    between these" is part of the plan and the card is the only place a member
    can read it without opening the app.
    """
    exercises: list[dict] = []
    for ex in routine.get("exercises") or []:
        title = (ex.get("title") or "").strip()
        if not title:
            continue
        details: list[list[float | int]] = []
        rep_only: list[int] = []
        for s in ex.get("sets") or []:
            weight = _as_float(s.get("weight_kg")) or 0.0
            reps = _as_int(s.get("reps")) or 0
            if weight > 0:
                details.append([weight, reps])
            elif reps > 0:
                rep_only.append(reps)
        exercises.append({
            "title": title,
            "set_count": len(ex.get("sets") or []),
            "set_details": details,
            "rep_only": rep_only,
            "notes": (ex.get("notes") or "").strip() or None,
            "rest_seconds": _rest_seconds(ex),
            "superset_id": ex.get("superset_id", ex.get("supersets_id")),
        })
    return {
        "id": str(routine.get("id") or ""),
        "title": (routine.get("title") or "Routine").strip() or "Routine",
        "folder_id": routine.get("folder_id"),
        "exercise_count": len(exercises),
        "exercises": exercises,
        "updated_at": routine.get("updated_at"),
    }


def index_routines(
    routines: list[dict], folders: list[dict] | None = None,
) -> dict[str, dict]:
    """Index routines by id as ``{id: {"title", "folder"}}`` for embed labels.

    ``folder`` is the folder's title or None; a workout embed shows
    "from **Push Pull / Arms**" when the routine sits in a folder and just the
    routine title when it doesn't."""
    folder_titles: dict[object, str] = {}
    for f in folders or []:
        fid = f.get("id")
        title = (f.get("title") or "").strip()
        if fid is not None and title:
            folder_titles[fid] = title
    out: dict[str, dict] = {}
    for r in routines or []:
        rid = str(r.get("id") or "")
        if not rid:
            continue
        out[rid] = {
            "title": (r.get("title") or "").strip(),
            "folder": folder_titles.get(r.get("folder_id")),
            # The list endpoint carries each routine's full exercise list, so
            # the planned rest timers ride along for free — a logged workout
            # never reports rest of its own, and this is the only way the feed
            # embed can show it without a second call per workout.
            "rest": routine_rest_index(r),
        }
    return out


def fetch_body_measurement(api_key: str, date: str) -> dict | None:
    """The measurement recorded for ``date`` (YYYY-MM-DD), or None if there is none.

    None rather than an exception for the 404: "nothing logged that day" is the
    common case on the write-back path, not a failure."""
    try:
        data = _get(api_key, f"/body_measurements/{date}")
    except HevyNotFound:
        return None
    return data if isinstance(data, dict) else None


def fetch_body_measurements(api_key: str, limit: int = 200) -> list[dict]:
    """The account's recent body measurements, newest-first.

    Pages at Hevy's documented maximum of 10 per request. ``limit`` exists
    because a member who has weighed in daily for years would otherwise cost
    hundreds of round trips on a one-time reconcile; capping it means an old
    account merges its recent history rather than all of it.
    """
    page_size = 10
    out: list[dict] = []
    page = 1
    while len(out) < limit:
        data = _get(
            api_key, "/body_measurements", {"page": page, "pageSize": page_size},
        )
        batch = (
            data.get("body_measurements", []) or []
            if isinstance(data, dict) else []
        )
        if not batch:
            break
        out.extend(batch)
        if len(batch) < page_size:
            break  # last page
        page += 1
        if page > 40:  # hard safety cap (400 entries) against a bad loop
            break
    return out[:limit]


def metrics_from_measurement(measurement: dict) -> dict:
    """Inverse of :func:`measurement_fields` — Hevy's fields as bot metrics.

    Returns the ``{metric_key: (value, unit)}`` shape ``db.add_body_metrics``
    expects, excluding weight (which is a weigh-in, not a composition metric,
    and goes through ``set_bodyweight``). Values outside
    :data:`_MEASUREMENT_BOUNDS` are dropped, so a bad entry in Hevy cannot ride
    back into the bot's own history.
    """
    units = {"fat_percent": "%", "lean_mass_kg": "kg"}
    out: dict[str, tuple[float, str]] = {}
    for metric_key, field in MEASUREMENT_FIELDS.items():
        if metric_key == "weight":
            continue
        value = _as_float((measurement or {}).get(field))
        if value is None:
            continue
        low, high = _MEASUREMENT_BOUNDS[field]
        if not (low <= value <= high):
            continue
        out[metric_key] = (value, units.get(field, ""))
    return out


def measurement_weight(measurement: dict) -> float | None:
    """The weigh-in in a Hevy measurement, or None if it has none or it's daft.

    Hevy lets an entry record only circumferences, so ``weight_kg`` is genuinely
    optional — such an entry describes no weigh-in and must not become one."""
    value = _as_float((measurement or {}).get("weight_kg"))
    if value is None:
        return None
    low, high = _MEASUREMENT_BOUNDS["weight_kg"]
    return value if low <= value <= high else None


def create_body_measurement(api_key: str, payload: dict) -> Any:
    """POST a new body measurement. Raises :class:`HevyConflict` if the date is taken."""
    return _request_retrying(
        api_key, "POST", "/body_measurements", payload=payload,
    )


def update_body_measurement(api_key: str, date: str, payload: dict) -> Any:
    """PUT an existing body measurement.

    Hevy overwrites **every** field on a PUT — anything omitted is set to null —
    so callers must send a complete object. :func:`merge_measurement` builds one.
    """
    return _request_retrying(
        api_key, "PUT", f"/body_measurements/{date}", payload=payload,
    )


def push_body_measurement(api_key: str, date: str, fields: dict) -> str:
    """Write a weigh-in to the member's Hevy body measurements. Idempotent.

    Returns ``"created"``, ``"updated"``, or ``"unchanged"``.

    Create-then-merge rather than a blind PUT, because Hevy's PUT nulls every
    field the payload omits. The bot only ever knows weight, body fat and lean
    mass, so a blind PUT would silently wipe the tape-measure fields (waist,
    chest, biceps, ...) that the member entered by hand in the Hevy app. On a
    409 we therefore re-read the day's entry and merge our values over it,
    leaving every field we have no opinion about exactly as it was.

    ``unchanged`` means Hevy already held these values, so the PUT was skipped —
    a re-import or a re-sent weigh-in costs one request and writes nothing.
    """
    if not fields:
        return "unchanged"
    try:
        create_body_measurement(api_key, {"date": date, **fields})
        return "created"
    except HevyConflict:
        pass
    existing = fetch_body_measurement(api_key, date) or {}
    merged = merge_measurement(existing, fields)
    if merged is None:
        return "unchanged"
    update_body_measurement(api_key, date, merged)
    return "updated"


# ---------------------------------------------------------------------------
# Pure mappers (no network — unit-tested)
# ---------------------------------------------------------------------------

def _as_float(value: Any) -> float | None:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


#: Body-measurement fields Hevy accepts that the bot can actually supply, mapped
#: from the metric keys in :data:`app.ha_client.METRICS`. Hevy also stores 14
#: circumference fields (waist, chest, biceps, ...) — no source the bot reads
#: reports those, so they are deliberately absent here and are preserved rather
#: than overwritten on update (see :func:`merge_measurement`).
MEASUREMENT_FIELDS: dict[str, str] = {
    "weight": "weight_kg",
    "body_fat_pct": "fat_percent",
    "fat_free_mass_kg": "lean_mass_kg",
}

#: Sanity bounds per Hevy field. A smart scale that glitches (a 6553.5 kg BLE
#: register is a real failure mode) must not be mirrored into the member's Hevy
#: account, where the bot cannot easily retract it.
_MEASUREMENT_BOUNDS: dict[str, tuple[float, float]] = {
    "weight_kg": (1.0, 500.0),
    "fat_percent": (1.0, 80.0),
    "lean_mass_kg": (1.0, 500.0),
}


def measurement_fields(
    weight_kg: float | None = None, metrics: dict | None = None,
) -> dict:
    """Build the Hevy body-measurement payload for one weigh-in.

    ``metrics`` is the bot's ``{metric_key: {"value": float, ...}}`` shape as
    produced by the Home Assistant scale import, so a member whose scale reports
    body fat and lean mass mirrors all three numbers into Hevy while a plain
    ``bw 82`` mirrors only the weight. Values outside
    :data:`_MEASUREMENT_BOUNDS` are dropped rather than clamped — a glitched
    reading should be absent from Hevy, not silently rewritten to a plausible
    lie.
    """
    raw: dict[str, Any] = {}
    if weight_kg is not None:
        raw["weight_kg"] = weight_kg
    for metric_key, field in MEASUREMENT_FIELDS.items():
        if field in raw:
            continue
        entry = (metrics or {}).get(metric_key)
        if isinstance(entry, dict):
            raw[field] = entry.get("value")
        elif entry is not None:
            raw[field] = entry
    out: dict[str, float] = {}
    for field, value in raw.items():
        number = _as_float(value)
        if number is None:
            continue
        low, high = _MEASUREMENT_BOUNDS[field]
        if not (low <= number <= high):
            LOG.warning(
                "Hevy: dropping out-of-range %s=%s from the measurement push",
                field, number,
            )
            continue
        out[field] = round(number, 2)
    return out


def merge_measurement(existing: dict, fields: dict) -> dict | None:
    """Overlay ``fields`` on an existing measurement, for a full-object PUT.

    Returns None when Hevy already holds exactly these values, so the caller can
    skip a pointless write. ``date`` is dropped because it lives in the URL, and
    every other field Hevy returned is carried through untouched — that is what
    stops a weight push from nulling the member's hand-entered circumferences.
    """
    merged = {
        k: v for k, v in (existing or {}).items()
        if k != "date" and v is not None
    }
    changed = False
    for field, value in (fields or {}).items():
        before = _as_float(merged.get(field))
        after = _as_float(value)
        if before is None or after is None or abs(before - after) >= 0.005:
            changed = True
        merged[field] = value
    return merged if changed else None


#: Hevy exercise-template ``type`` values where ``weight_kg`` is **added to**
#: bodyweight rather than being the whole load: "Pull Up (Weighted)", "Chest Dip
#: (Weighted)", "Push Up (Weighted)", "Negative Pull Up", ...
BODYWEIGHT_ADDED_TYPES = frozenset({"bodyweight_weighted"})

#: ...and where it is the machine/band **assistance** taken off them: "Pull Up
#: (Assisted)", "Pull Up (Band)", "Chin Up (Assisted)", "Chest Dip (Assisted)".
BODYWEIGHT_ASSISTED_TYPES = frozenset({"bodyweight_assisted"})


def workout_to_lifts(
    workout: dict, templates: dict | None = None,
    equipment_overrides: dict[str, str] | None = None,
) -> list[Lift]:
    """Map a Hevy workout's exercises/sets to canonical :class:`Lift` rows.

    One ``Lift`` per *weighted* working set (positive ``weight_kg``); sets with
    no weight (bodyweight-only or cardio) are skipped so they don't pollute the
    lift log. Exercise titles are run through :func:`aliases.canonicalize` so a
    Hevy "Bench Press (Barbell)" lands on the same equipment as a chat-logged
    "bench".

    ``templates`` (from :func:`index_templates`) resolves the one case the title
    alone cannot. "Pull Up (Assisted)" and "Pull Up (Weighted)" both canonicalize
    to ``pull ups``, which the bot treats as an assistance-logged lift — so
    without the template a *weighted* pull-up at +20kg is read as 20kg of
    assistance and its true load comes out as bodyweight **minus** 20 instead of
    plus. That is a ~40kg error at a 100kg bodyweight, in the wrong direction,
    and it makes adding weight look like a regression. Hevy states which it is in
    the template's ``type``, so consult it and set ``bodyweight_add``
    accordingly. With no template the old reading stands: assistance is the far
    commoner logging style and is what the equipment name already implies.

    ``equipment_overrides`` maps a template id straight to an equipment name —
    the operator's dashboard decisions. Keyed on the template id rather than
    the title so the mapping survives Hevy renaming the exercise, and consulted
    before :func:`canonicalize` so an override always wins.
    """
    out: list[Lift] = []
    for ex in _rows(workout.get("exercises")):
        title = str(ex.get("title") or "").strip()
        if not title:
            continue
        tid = str(ex.get("exercise_template_id") or "")
        equipment = (equipment_overrides or {}).get(tid) or canonicalize(title)
        template = (templates or {}).get(tid)
        kind = (
            str(template.get("type") or "").strip().lower()
            if isinstance(template, dict) else ""
        )
        bodyweight_add = kind in BODYWEIGHT_ADDED_TYPES
        assisted, _, _ = _load_rules(ex, templates)
        for s in _rows(ex.get("sets")):
            weight = _set_number(s.get("weight_kg"))
            if weight is None or weight <= 0:
                continue
            reps = _as_int(s.get("reps"))
            out.append(Lift(
                equipment=equipment,
                weight_kg=weight,
                bodyweight_add=bodyweight_add,
                hevy_assisted=assisted,
                reps=reps,
                raw=f"hevy:{title}",
                confident=True,
                structured=True,
            ))
    return out


def _iso_dt(value: Any) -> datetime | None:
    """Parse a Hevy ISO-8601 timestamp to a datetime, or None (pure helper)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


# Hevy Help Centre, article 44098622782487. Only these library movements
# use the member's full bodyweight. Push-ups, bench dips, machine dips and
# custom exercises must not gain a bodyweight term just because of their type.
_FULL_BODYWEIGHT = frozenset({
    "pullup", "chinup", "dip", "chestdip", "tricepsdip", "tricepdip",
    "handstandpushup",
})


def _load_rules(ex: dict, templates: dict | None) -> tuple[bool, bool, bool]:
    """Return (assisted, uses bodyweight, custom) for API or saved exercises."""
    template = (templates or {}).get(str(ex.get("exercise_template_id") or ""))
    template = template if isinstance(template, dict) else {}
    kind = str(template.get("type") or ex.get("kind") or ex.get("type") or "").strip().lower()
    custom = template.get("is_custom") or ex.get("is_custom")
    name = str(template.get("title") or ex.get("load_title") or ex.get("title") or "").casefold()
    name = "".join(c for c in name if c.isalpha())
    # Older imports may have only the title. Keep assistance out of tonnage
    # and heaviest sets even when the template catalogue is unavailable.
    assisted = kind in BODYWEIGHT_ASSISTED_TYPES or (
        not kind and (name.startswith("assisted") or name.endswith("assisted")
                      or name in {"pullupband", "chinupband"})
    )
    name = name.removeprefix("assisted").removeprefix("weighted")
    name = name.removesuffix("assisted").removesuffix("weighted").removesuffix("band")
    eligible = (
        not custom and name.removesuffix("s") in _FULL_BODYWEIGHT
        and (assisted or kind in BODYWEIGHT_ADDED_TYPES
             or kind in {"", "reps_only", "bodyweight", "bodyweight_reps"})
    )
    return assisted, eligible, bool(custom)


def _rows(value: Any) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _set_number(value: Any) -> float | None:
    number = _as_float(value)
    if isinstance(value, bool) or number is None or not 0 <= number <= 10**9:
        return None
    return number


def _set_count(value: Any) -> int:
    number = _set_number(value)
    return int(number) if number is not None and number.is_integer() else 0


def _set_weight(row: dict, assisted: bool) -> float | None:
    # Reps-only sets have no added load. Unknown assistance, on the other
    # hand, must not silently become an unassisted full-bodyweight set.
    value = row.get("weight_kg")
    return 0.0 if value is None and not assisted else _set_number(value)


def _volume_kg(value: Decimal) -> int | float:
    rounded = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return int(rounded) if rounded == int(rounded) else float(rounded)


# This is an explicit session total, never a body measurement. Bound the
# integer part to nine digits and require exact groups of three after commas.
_VOLUME_NOTE = re.compile(
    r"Hevy volume:[ \t]*(0|[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})"
    r"(\.[0-9])?[ \t]*kg",
    re.IGNORECASE | re.ASCII,
)


def _volume_note(description: str | None) -> tuple[int | float | None, str | None]:
    """Return the single declared total and the remaining feed text."""
    if not description:
        return None, description
    lines = description.splitlines(keepends=True)
    candidates = [
        i for i, line in enumerate(lines) if line.strip().lower().startswith("hevy volume:")
    ]
    if len(candidates) != 1:
        return None, description
    index = candidates[0]
    match = _VOLUME_NOTE.fullmatch(lines[index].strip())
    if not match:
        return None, description
    total = Decimal(match[1].replace(",", "") + (match[2] or ""))
    del lines[index]
    return _volume_kg(total), "".join(lines).strip() or None


def feed_description(description: str | None) -> str | None:
    """Omit a recognized volume declaration from the Discord workout note."""
    return _volume_note(description)[1]


def summarize_workout(
    workout: dict, templates: dict | None = None, *, bodyweight_kg: float | None = None,
) -> dict:
    """Shared summary for the feed and saved workout details.

    The caller may provide the Hevy weight for this session. Only volume
    incorporates it. No measurement or derived per-set load is returned.
    All sets, including warmups, contribute to volume. Preserve the original
    working weights for the feed and exclude assistance from heaviest sets.
    """
    weight_at_session = _set_number(bodyweight_kg)
    low, high = _MEASUREMENT_BOUNDS["weight_kg"]
    bodyweight = Decimal(str(weight_at_session)) if (
        weight_at_session is not None and low <= weight_at_session <= high
    ) else Decimal(0)
    description = str(workout.get("description") or "").strip() or None
    declared, _ = _volume_note(description)
    partial = False
    exercises = _rows(workout.get("exercises"))
    set_count = working_sets = warmup_sets = total_reps = 0
    drop_sets = failure_sets = 0
    volume = Decimal(0)
    distance_m = 0.0
    active_seconds = 0
    bodyweight_reps = 0
    best_rpe: float | None = None
    top: tuple[str, float, int] | None = None
    ex_summaries: list[dict] = []
    for ex in exercises:
        title = str(ex.get("title") or "").strip()
        assisted, eligible, custom_exercise = _load_rules(ex, templates)
        ex_sets = _rows(ex.get("sets"))
        ex_volume = Decimal(0)
        ex_reps = 0
        ex_distance = 0.0
        ex_seconds = 0
        ex_custom = 0.0
        ex_rpe: float | None = None
        ex_top: tuple[float, int] | None = None
        ex_set_details: list[list[float | int]] = []
        for s in ex_sets:
            logged = _set_weight(s, assisted)
            weight = logged or 0.0
            reps = _set_count(s.get("reps"))
            set_type = str(s.get("type") or "normal").strip().lower()
            if weight > 0 and set_type != "warmup":
                # Working sets only: the breakdown line answers "what did the
                # working weight look like", and warmups already have their own
                # count in the header.
                ex_set_details.append([weight, reps])
            set_count += 1
            if set_type == "warmup":
                warmup_sets += 1
            else:
                working_sets += 1
                if set_type == "dropset":
                    drop_sets += 1
                elif set_type == "failure":
                    failure_sets += 1
            total_reps += reps
            ex_reps += reps
            if weight <= 0:
                bodyweight_reps += reps
            if reps and (
                (eligible and (not bodyweight or logged is None))
                or (assisted and not custom_exercise and not eligible)
            ):
                partial = True
            if logged is not None:
                load = Decimal(str(logged))
                if assisted:
                    load = max(0, bodyweight - load) if eligible else 0
                elif eligible:
                    load += bodyweight
                ex_volume += load * reps
            metres = _set_number(s.get("distance_meters")) or 0.0
            if metres > 0:
                distance_m += metres
                ex_distance += metres
            seconds = _set_count(s.get("duration_seconds"))
            if seconds > 0:
                active_seconds += seconds
                ex_seconds += seconds
            custom = _set_number(s.get("custom_metric")) or 0.0
            if custom > 0:
                ex_custom += custom
            rpe = _set_number(s.get("rpe"))
            if rpe is not None:
                if best_rpe is None or rpe > best_rpe:
                    best_rpe = rpe
                if ex_rpe is None or rpe > ex_rpe:
                    ex_rpe = rpe
            if not assisted and weight > 0 and (top is None or weight > top[1]):
                top = (title, weight, reps)
            if not assisted and weight > 0 and (ex_top is None or weight > ex_top[0]):
                ex_top = (weight, reps)
        volume += ex_volume
        ex_summaries.append({
            "title": title or "Exercise",
            "assisted": assisted,
            "sets": len(ex_sets),
            "reps": ex_reps,
            "best_weight_kg": ex_top[0] if ex_top else None,
            "best_reps": ex_top[1] if ex_top else None,
            "set_details": ex_set_details,
            "volume_kg": _volume_kg(ex_volume),
            "template_id": str(ex.get("exercise_template_id") or "") or None,
            "notes": str(ex.get("notes") or "").strip() or None,
            # Normally absent from a workout payload — read anyway so that if
            # Hevy ever does report it, the real number beats the routine's plan.
            "rest_seconds": _rest_seconds({**ex, "sets": ex_sets}),
            "rpe": ex_rpe,
            "distance_m": round(ex_distance) if ex_distance else None,
            "duration_seconds": ex_seconds or None,
            # Raw sum of Hevy's per-set custom metric. What it *means* depends
            # on the exercise template's type (floors for stair machines, steps
            # for treadmills), so it is summed here but only labelled by the
            # renderer, which has the template. Never totalled per workout —
            # floors + steps is not a number.
            "custom_metric": ex_custom or None,
            # The real payload uses ``superset_id``; Hevy's own OpenAPI spec
            # says ``supersets_id`` and is wrong (verified live). Read both.
            "superset_id": ex.get("superset_id", ex.get("supersets_id")),
        })
    start = _iso_dt(workout.get("start_time") or workout.get("created_at"))
    end = _iso_dt(workout.get("end_time"))
    duration_seconds = (
        int((end - start).total_seconds())
        if start and end and bool(start.tzinfo) == bool(end.tzinfo) and end > start
        else _set_count(workout.get("duration_s")) or None
    )
    total_kg = declared if declared is not None else _volume_kg(volume)
    return {
        "id": str(workout.get("id") or ""),
        "title": str(workout.get("title") or "Workout").strip() or "Workout",
        "description": description,
        "routine_id": str(workout.get("routine_id") or "") or None,
        "exercise_count": len(exercises),
        "set_count": set_count,
        "working_set_count": working_sets,
        "warmup_set_count": warmup_sets,
        "dropset_count": drop_sets,
        "failure_set_count": failure_sets,
        "total_reps": total_reps,
        "bodyweight_reps": bodyweight_reps,
        "volume_kg": total_kg,
        "volume_source": "note" if declared is not None else "partial" if partial else "sets",
        "distance_m": round(distance_m) if distance_m else None,
        "active_seconds": active_seconds or None,
        "best_rpe": best_rpe,
        "duration_seconds": duration_seconds,
        # The feed omits the volume field for sessions with no known load.
        "has_lifts": total_kg > 0,
        "top": (
            {"title": top[0], "weight_kg": top[1], "reps": top[2]}
            if top else None
        ),
        "exercises": ex_summaries,
        "start_time": workout.get("start_time") or workout.get("created_at"),
        "end_time": workout.get("end_time"),
        "updated_at": workout.get("updated_at"),
    }

#: Hevy's MuscleGroup vocabulary, prettified for display. Anything absent (a new
#: group Hevy adds later) falls back to a title-cased version of the raw value,
#: so an unknown group degrades to a readable label instead of vanishing.
MUSCLE_LABELS: dict[str, str] = {
    "abdominals": "Abs", "shoulders": "Shoulders", "biceps": "Biceps",
    "triceps": "Triceps", "forearms": "Forearms", "quadriceps": "Quads",
    "hamstrings": "Hamstrings", "calves": "Calves", "glutes": "Glutes",
    "abductors": "Abductors", "adductors": "Adductors", "lats": "Lats",
    "upper_back": "Upper back", "traps": "Traps", "lower_back": "Lower back",
    "chest": "Chest", "cardio": "Cardio", "neck": "Neck",
    "full_body": "Full body", "other": "Other",
}


def muscle_label(group: str) -> str:
    """Display name for a Hevy muscle-group key."""
    key = (group or "").strip().lower()
    return MUSCLE_LABELS.get(key) or key.replace("_", " ").capitalize() or "Other"


#: How much of an exercise's volume a *secondary* muscle group is credited with,
#: relative to the primary. Hevy tags e.g. a Lat Pulldown as lats + upper back,
#: biceps and forearms; counting only the primary made a pulling day read as
#: pure "Lats" and hid the arm work entirely. Half is a judgement call, not a
#: measurement — it is the conventional rule of thumb for assisting muscles, and
#: the ranking is far more robust to the exact number than the raw totals are.
SECONDARY_SHARE = 0.5


def muscle_split(summary: dict, templates: dict) -> list[tuple[str, int]]:
    """Volume per muscle group, heaviest first, secondaries included.

    ``templates`` maps ``exercise_template_id`` to a template dict; exercises
    whose template isn't in the map are skipped rather than bucketed as "other",
    so a partially-loaded catalogue under-reports instead of lying.

    Each exercise's volume is **apportioned** across the muscles Hevy tags it
    with — the primary at 1, each secondary at :data:`SECONDARY_SHARE`, then
    normalised so the shares sum to one. Apportioning rather than crediting each
    muscle the full amount keeps the invariant that the split adds up to the
    workout's total volume, which is printed right above it in the embed; the
    obvious alternative (give lats 850kg *and* biceps 850kg) prints numbers that
    silently exceed the session total and cannot be reconciled by a reader.

    An exercise Hevy tags with no secondaries is unaffected: its primary takes
    the whole volume exactly as before.

    This is deliberately **display-only** and keyed off the template id. Muscle
    groups are never fed back into :func:`app.aliases.canonicalize`: equipment
    identity drives PRs, leaderboards and a boot-time re-canonicalisation pass
    that deletes colliding rows, and none of that should shift because Hevy
    re-tagged an exercise.
    """
    totals: dict[str, float] = {}
    for ex in summary.get("exercises") or []:
        template = templates.get(ex.get("template_id") or "")
        if not isinstance(template, dict):
            continue
        primary = (template.get("primary_muscle_group") or "").strip().lower()
        if not primary:
            continue
        volume = float(ex.get("volume_kg") or 0)
        if volume <= 0:
            continue
        shares: dict[str, float] = {primary: 1.0}
        for raw in template.get("secondary_muscle_groups") or []:
            group = str(raw or "").strip().lower()
            # A group listed as both primary and secondary keeps its full
            # weight rather than being topped up past it.
            if group and group not in shares:
                shares[group] = SECONDARY_SHARE
        denominator = sum(shares.values()) or 1.0
        for group, share in shares.items():
            totals[group] = totals.get(group, 0.0) + volume * share / denominator
    ranked = sorted(
        ((g, round(v)) for g, v in totals.items() if v > 0),
        key=lambda pair: (-pair[1], pair[0]),
    )
    return [pair for pair in ranked if pair[1] > 0]


#: Template types whose ``custom_metric`` has a display label. Everything else
#: keeps the raw number out of the embed rather than showing an unlabelled sum.
CUSTOM_METRIC_LABELS: dict[str, str] = {
    "floors_duration": "floors",
    "steps_duration": "steps",
}


def superset_marks(exercises: list[dict]) -> list[bool]:
    """Which exercise-summary entries belong to a multi-member superset.

    Positional (``marks[i]`` describes ``exercises[i]``). An exercise is marked
    only when at least one *other* exercise shares its superset id — a lone
    survivor of a deleted partner is not a superset. Membership tests use
    ``is not None`` because Hevy numbers supersets from **0**, and a truthiness
    check would silently unmark the first superset in every workout.
    """
    counts: dict[object, int] = {}
    for ex in exercises or []:
        sid = ex.get("superset_id")
        if sid is not None:
            counts[sid] = counts.get(sid, 0) + 1
    return [
        ex.get("superset_id") is not None
        and counts.get(ex.get("superset_id"), 0) > 1
        for ex in exercises or []
    ]


def index_templates(templates: list[dict]) -> dict[str, dict]:
    """Index a template list by id, keeping only the fields the bot displays."""
    out: dict[str, dict] = {}
    for template in templates or []:
        tid = str(template.get("id") or "")
        if not tid:
            continue
        out[tid] = {
            "title": (template.get("title") or "").strip(),
            "type": (template.get("type") or "").strip().lower(),
            "primary_muscle_group": (
                template.get("primary_muscle_group") or ""
            ).strip().lower(),
            # Hevy tags most templates with assisting muscles too (252 of the
            # 451 in the live catalogue, up to seven on one exercise). Kept so
            # :func:`muscle_split` can credit them — dropping the key here was
            # what made a pulling day read as pure "Lats".
            "secondary_muscle_groups": [
                str(g or "").strip().lower()
                for g in (template.get("secondary_muscle_groups") or [])
                if str(g or "").strip()
            ],
            # Hevy's OpenAPI spec names this field ``equipment_category``;
            # the live API actually sends ``equipment`` (verified against a
            # real account, like the supersets_id/superset_id mismatch). Read
            # both so a spec-compliant future response keeps working.
            "equipment_category": (
                template.get("equipment") or template.get("equipment_category")
                or ""
            ).strip().lower(),
            "is_custom": bool(template.get("is_custom")),
        }
    return out

