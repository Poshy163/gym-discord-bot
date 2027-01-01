"""Authenticated, single-owner web app. No guild or gateway lookups."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from yarl import URL

from . import (
    hevy_volume,
    personal,
    personal_apple,
    personal_audit,
    personal_coverage,
    personal_health,
    personal_hevy,
    personal_maps,
    personal_phone,
    personal_route_details,
    personal_strava,
    personal_workouts,
    targets,
)
from .personal_scale import PersonalScale

LOG = logging.getLogger("gymbot.webui")
STATIC = Path(__file__).with_name("static")
PHONE_RECEIVER = web.AppKey("phone_receiver", web.Application)
SESSION_COOKIE = "gymdash_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
REMEMBER_SESSION_TTL_SECONDS = 30 * 24 * 3600
DASHBOARD_TABS = ("overview", "weight", "training", "hevy", "health", "nutrition", "settings")
SETTINGS = {
    "DISPLAY_TIMEZONE", "WEBUI_PORT", "MAX_WEIGHT_KG",
    "BACKUP_KEEP", "BACKUP_HOUR", "BACKUP_MINUTE",
    "HA_DISABLED", "HA_POLL_MINUTES", "HA_BACKFILL_DAYS", "HA_VERIFY_SSL", "HA_IGNORE_ENTITIES",
    "HEVY_DISABLED", "HEVY_POLL_MINUTES", "HEVY_EDIT_SYNC", "HEVY_FEED_CHANNEL_ID",
    "DISCORD_TOKEN", "ADMIN_USER_IDS", "COMMAND_SCOPE", "GUILD_ID",
    "STRAVA_DISABLED", "STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "STRAVA_MAPBOX_TOKEN",
}


def _esc(text: str) -> str:
    """Escape untrusted text before it goes into one of the HTML templates."""
    return html.escape(str(text), quote=True)


def _safe_next(raw: str | None) -> str:
    """Sanitise a post-login redirect target.

    ``next`` is attacker-controllable on an unauthenticated page, so anything
    that is not plainly a same-origin absolute path collapses to ``/``. The
    rejected cases, and why each matters:

    * ``https://evil.example`` — absolute URL, another origin.
    * ``//evil.example`` — protocol-relative; browsers treat it as another
      origin even though it starts with a slash.
    * ``/\\evil.example`` — browsers normalise backslashes to forward slashes,
      so this becomes protocol-relative too. This is the bypass that catches
      naive "starts with / and not //" checks.
    * anything containing CR, LF, TAB or NUL — those would be smuggled into the
      ``Location`` response header.
    """
    if not raw:
        return "/"
    if any(ch in raw for ch in "\r\n\t\x00"):
        return "/"
    if "\\" in raw:
        return "/"
    if not raw.startswith("/") or raw.startswith("//"):
        return "/"
    # Final catch-all: the value ends up in web.HTTPFound, which parses it with
    # yarl. Something like "/[" raises ValueError("Invalid IPv6 URL") there and
    # would surface as a 500 on the login POST -- losing the operator's sign-in
    # to a crafted link. Parse it here instead and fall back quietly.
    try:
        URL(raw)
    except Exception:  # noqa: BLE001 - any parse failure means "not usable"
        return "/"
    return raw


async def _json_body(request: "web.Request") -> dict:
    """Parse a JSON request body, 400ing on anything that isn't an object."""
    try:
        body = await request.json()
    except Exception:
        raise web.HTTPBadRequest(text="invalid json")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="expected a JSON object")
    return body


def _set_session_cookie(
    request: "web.Request", resp, token: str, *, remember: bool = False,
) -> None:
    """Set the session cookie, adding Secure only when the request arrived
    over HTTPS.

    Setting Secure unconditionally would break every plain-HTTP LAN deployment
    (the cookie would be set and never sent back), so it keys off the proxy's
    X-Forwarded-Proto and the request scheme instead.
    """
    https = (
        request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
        == "https"
        or request.scheme == "https"
    )
    resp.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="Lax",
        max_age=REMEMBER_SESSION_TTL_SECONDS if remember else None,
        secure=https, path="/",
    )


class _Sessions:
    """Short in-memory sessions plus hashed 30-day remembered sessions."""

    def __init__(self, db) -> None:
        self._db = db
        self._store: dict[str, float] = {}
        self._db.web_sessions_prune()

    @staticmethod
    def _digest(token: str) -> str:
        # A remembered operator session must not carry into the private journal.
        return hashlib.sha256(b"personal-v1:" + token.encode("utf-8")).hexdigest()

    def create(self, *, remember: bool = False) -> str:
        token = secrets.token_urlsafe(32)
        if remember:
            expires_at = datetime.now(timezone.utc) + timedelta(
                seconds=REMEMBER_SESSION_TTL_SECONDS,
            )
            self._db.web_session_add(self._digest(token), expires_at)
        else:
            self._store[token] = time.time() + SESSION_TTL_SECONDS
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        exp = self._store.get(token)
        if exp is not None and exp < time.time():
            self._store.pop(token, None)
            exp = None
        if exp is not None:
            return True
        return self._db.web_session_valid(self._digest(token))

    def drop(self, token: str | None) -> None:
        if token:
            self._store.pop(token, None)
            self._db.web_session_remove(self._digest(token))

    def clear(self) -> None:
        """Invalidate every live session (used when the password is rotated)."""
        self._store.clear()
        self._db.web_sessions_clear()


# Login brute-force guard: after this many wrong passwords from one IP within
# the window, that IP is locked out for the cooldown. Counts reset on success.
LOGIN_MAX_FAILS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60


class _LoginThrottle:
    """Per-IP failed-login counter with a temporary lockout.

    In-process and best-effort (a determined attacker behind rotating IPs isn't
    stopped), but it turns the single shared password from "unlimited online
    guessing" into "5 tries per IP per 15 min", which is the point."""

    def __init__(self) -> None:
        self._fails: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def locked_for(self, ip: str) -> int:
        """Seconds remaining on this IP's lockout, or 0 if not locked."""
        until = self._locked_until.get(ip, 0.0)
        remaining = until - time.time()
        return int(remaining) if remaining > 0 else 0

    def record_failure(self, ip: str) -> None:
        now = time.time()
        recent = [t for t in self._fails.get(ip, []) if now - t < LOGIN_LOCKOUT_SECONDS]
        recent.append(now)
        self._fails[ip] = recent
        if len(recent) >= LOGIN_MAX_FAILS:
            self._locked_until[ip] = now + LOGIN_LOCKOUT_SECONDS
            self._fails[ip] = []

    def record_success(self, ip: str) -> None:
        self._fails.pop(ip, None)
        self._locked_until.pop(ip, None)


def build_app(
    *, db, password: str = "", auth=None, settings=None, supervisor=None,
    display_tz=timezone.utc,
) -> web.Application:
    """Build the same dashboard for the supervisor and the local preview."""
    sessions = _Sessions(db)
    login_throttle = _LoginThrottle()
    shell = (STATIC / "index.html").read_text(encoding="utf-8")
    if personal.owner_id(db) is None and not personal.candidates(db):
        personal.bind(db, str(personal.LOCAL))

    def _owner():
        return personal.owner_id(db)

    scale = PersonalScale(db, settings, _owner)
    health_history = personal_health.DailyHistory()
    auditing = asyncio.Lock()
    uploading = asyncio.Lock()

    async def poll_scale(_app):
        task = asyncio.create_task(scale.poll())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _display_tz():
        return display_tz() if callable(display_tz) else display_tz

    def _claimed():
        return auth.is_claimed() if auth is not None else True

    def _authed(request: web.Request) -> bool:
        return sessions.valid(request.cookies.get(SESSION_COOKIE))

    def _require(request: web.Request) -> None:
        # The unclaimed check comes FIRST and deliberately does not rely on
        # "no session can exist yet". Binding the port without a password must
        # not open a single API route, and leaning on session absence for that
        # would be one refactor away from a data leak.
        if not _claimed():
            raise web.HTTPUnauthorized(text="setup required")
        if not _authed(request):
            raise web.HTTPUnauthorized(text="login required")

    def _client_ip(request: web.Request) -> str:
        # There is no trusted-proxy list. Use the connection peer for both
        # throttling and audit logs, even if several clients share a proxy.
        return request.remote or "?"

    def _actor(request: web.Request) -> str:
        return f"web:{_client_ip(request)}"

    def _login_page(request: web.Request, error: str = "") -> str:
        """LOGIN_HTML with the post-login target and any error filled in."""
        nxt = _safe_next(request.query.get("next"))
        # safe="/" so ?, = and & inside the target are percent-encoded. Leaving
        # them literal split a multi-parameter target at the first & when the
        # form was submitted -- "/activity?guild=1&days=30" came back as
        # next="/activity?guild=1" plus a stray days=30, silently dropping part
        # of the view the operator was returning to.
        body = LOGIN_HTML.replace(
            'action="/login"',
            f'action="/login?next={_esc(quote(nxt, safe="/"))}"',
        )
        return body.replace("<!--ERR-->", error)

    async def login_get(request: web.Request) -> web.Response:
        if not _claimed():
            raise web.HTTPFound("/setup")
        if _authed(request):
            raise web.HTTPFound(_safe_next(request.query.get("next")))
        return web.Response(text=_login_page(request), content_type="text/html")

    # ---- first-boot claim -------------------------------------------------

    async def setup_get(request: web.Request) -> web.Response:
        """The claim page. Unauthenticated by necessity — nothing exists yet."""
        if _claimed():
            raise web.HTTPFound("/login")
        return web.Response(
            text=SETUP_HTML.replace("<!--ERR-->", ""), content_type="text/html",
        )

    async def setup_post(request: web.Request) -> web.Response:
        if _claimed():
            raise web.HTTPFound("/login")
        ip = _client_ip(request)
        data = await request.post()
        password = str(data.get("password", ""))
        confirm = str(data.get("password2", ""))
        remember = str(data.get("remember", "")).lower() in {
            "1", "true", "on", "yes",
        }

        error = None
        if password != confirm:
            error = "Those two passwords don't match."
        else:
            error = auth.claim(password, actor=_actor(request))

        if error:
            body = SETUP_HTML.replace(
                "<!--ERR-->", f'<p class="err" role="alert">{_esc(error)}</p>',
            )
            return web.Response(text=body, content_type="text/html", status=400)

        # Record who took the instance. The claim is unauthenticated by design,
        # so attribution is the only accountability available.
        try:
            db.add_audit(
                0, "settings", "dashboard_claimed",
                actor_name=_actor(request),
                detail=f"Dashboard claimed from {ip}",
            )
        except Exception:  # noqa: BLE001 - never block setup on the audit write
            LOG.warning("Could not audit the dashboard claim", exc_info=True)

        token = sessions.create(remember=remember)
        resp = web.HTTPFound("/")
        _set_session_cookie(request, resp, token, remember=remember)
        LOG.warning("Dashboard claimed from %s.", ip)
        raise resp

    async def login_post(request: web.Request) -> web.Response:
        ip = _client_ip(request)
        locked = login_throttle.locked_for(ip)
        if locked:
            mins = max(1, locked // 60)
            LOG.warning("Dashboard login blocked (locked out) from %s", ip)
            body = _login_page(
                request,
                f'<p class="err" role="alert">Too many attempts. Try again in ~{mins} min.</p>',
            )
            return web.Response(
                text=body, content_type="text/html", status=429,
                headers={"Retry-After": str(locked)},
            )
        data = await request.post()
        supplied = str(data.get("password", ""))
        remember = str(data.get("remember", "")).lower() in {
            "1", "true", "on", "yes",
        }
        # Constant-time compare so the form can't be used as a timing oracle.
        # ``auth`` (when injected) checks the stored PBKDF2 hash and the legacy
        # environment pin; without it we fall back to the static comparison the
        # module has always used.
        if auth is not None:
            ok = auth.verify(supplied)
        else:
            ok = bool(password) and hmac.compare_digest(supplied.encode(), password.encode())
        if ok:
            login_throttle.record_success(ip)
            token = sessions.create(remember=remember)
            resp = web.HTTPFound(_safe_next(request.query.get("next")))
            _set_session_cookie(request, resp, token, remember=remember)
            LOG.info("Dashboard login from %s", _actor(request))
            raise resp
        login_throttle.record_failure(ip)
        LOG.warning("Failed dashboard login from %s", ip)
        body = _login_page(
            request, '<p class="err" role="alert">Wrong password.</p>',
        )
        return web.Response(text=body, content_type="text/html", status=401)

    async def logout_post(request: web.Request) -> web.Response:
        sessions.drop(request.cookies.get(SESSION_COOKIE))
        resp = web.HTTPFound("/login")
        resp.del_cookie(SESSION_COOKIE, path="/")
        raise resp

    async def index(request: web.Request) -> web.Response:
        if not _claimed():
            raise web.HTTPFound("/setup")
        if not _authed(request):
            # Carry the requested view through the login round-trip, so a
            # bookmarked /weight lands there instead of dumping you on the
            # overview and making you navigate back.
            target = request.path_qs
            raise web.HTTPFound(
                "/login" if target == "/"
                else f"/login?next={quote(target, safe='')}"
            )
        return web.Response(text=shell, content_type="text/html")

    def _need_settings() -> None:
        if settings is None:
            raise web.HTTPServiceUnavailable(
                text="Settings are not available in this deployment.",
            )

    async def api_settings(request: web.Request) -> web.Response:
        _need_settings()
        payload = settings.describe()
        groups = []
        for group in payload["groups"]:
            items = [item for item in group["items"] if item["key"] in SETTINGS]
            if items:
                groups.append({**group, "items": items})
        worker = supervisor.status() if supervisor else {"state": "not_configured"}
        style = settings.current()["STRAVA_MAP_STYLE"]
        return web.json_response({
            "legacy_map_style": style if style in {"outdoors-v12", "satellite-streets-v12", "streets-v12",
                                                    "satellite-v9"} else "custom",
            "groups": groups, "pending": sorted(SETTINGS.intersection(payload["pending"])),
            "worker": {"state": worker["state"], "headline": worker.get("headline", "")},
        })

    async def api_settings_set(request: web.Request) -> web.Response:
        _need_settings()
        body = await _json_body(request)
        key = str(body.get("key", ""))
        if key not in SETTINGS:
            raise web.HTTPBadRequest(text="Unknown or retired setting.")
        if "value" not in body:
            raise web.HTTPBadRequest(text="missing value")
        value = body["value"]
        result = settings.set(
            key, None if value is None else str(value), actor=_actor(request),
        )
        if not result.get("ok"):
            return web.json_response(result, status=400)
        if key == "DISPLAY_TIMEZONE":
            targets.configure(settings.current()[key])
        if result["apply"] == "hot" and key in {"ADMIN_USER_IDS", "MAX_WEIGHT_KG"} and supervisor:
            await supervisor.reload_hot()
        return web.json_response(result)

    async def api_settings_apply(request: web.Request) -> web.Response:
        _need_settings()
        if supervisor is None:
            raise web.HTTPServiceUnavailable(text="No process manager.")
        await supervisor.restart("settings applied")
        return web.json_response({"ok": True})

    async def api_worker(request: web.Request) -> web.Response:
        if supervisor is None:
            raise web.HTTPServiceUnavailable(text="No process manager.")
        if request.method == "POST":
            body = await _json_body(request)
            action = str(body.get("action", ""))
            if action == "restart":
                await supervisor.restart("requested from the dashboard")
            elif action == "stop":
                await supervisor.stop()
            else:
                raise web.HTTPBadRequest(text="unknown action")
        return web.json_response({"state": supervisor.status()["state"]})

    async def api_timezones(request: web.Request) -> web.Response:
        try:
            from zoneinfo import available_timezones
            zones = sorted(available_timezones())
        except Exception:  # noqa: BLE001
            zones = ["UTC"]
        return web.json_response({"timezones": zones})

    async def api_password(request: web.Request) -> web.Response:
        if auth is None:
            raise web.HTTPServiceUnavailable(text="Password changes are not "
                                                  "available in this deployment.")
        body = await _json_body(request)
        error = auth.change(str(body.get("old", "")), str(body.get("new", "")))
        if error:
            return web.json_response({"ok": False, "error": error}, status=400)
        # Rotating the password must invalidate existing cookies — otherwise a
        # remembered session minted with the OLD password keeps working, which
        # is exactly what you are trying to stop when you rotate it.
        sessions.clear()
        LOG.warning("Dashboard password changed by %s.", _actor(request))
        return web.json_response({"ok": True})

    async def api_hevy_overview(request: web.Request) -> web.Response:
        data = await asyncio.to_thread(personal_hevy.overview, db, _uid())
        cfg = settings.current() if settings is not None else None
        data["bridge"] = {
            "state": supervisor.status()["state"] if supervisor else "not_configured",
            "disabled": bool(cfg and cfg["HEVY_DISABLED"]),
            "feed_configured": bool(cfg and cfg["HEVY_FEED_CHANNEL_ID"]),
            "poll_minutes": cfg["HEVY_POLL_MINUTES"] if cfg else None,
        }
        return web.json_response(data)

    async def api_hevy_scale_volume(request: web.Request) -> web.Response:
        body = await _json_body(request)
        if set(body) != {"enabled"}:
            raise web.HTTPBadRequest(text="Supply only the scale volume preference.")
        try:
            await asyncio.to_thread(hevy_volume.configure, db, _uid(), body["enabled"])
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        return web.json_response({"enabled": body["enabled"]})

    async def api_hevy_workout(request: web.Request) -> web.Response:
        data = await asyncio.to_thread(personal_hevy.workout, db, _uid(), request.match_info["key"])
        if data is None:
            raise web.HTTPNotFound(text="Workout unavailable. Refresh Training to check for changes.")
        return web.json_response(data)

    async def api_hevy_volume(request: web.Request) -> web.Response:
        body = await _json_body(request)
        if set(body) != {"volume_kg", "volume_version"} or not isinstance(body["volume_version"], str):
            raise web.HTTPBadRequest(text="Supply the workout version and total volume.")
        try:
            data = await asyncio.to_thread(
                personal_hevy.set_volume, db, _uid(), request.match_info["key"],
                body["volume_version"], body["volume_kg"],
            )
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        if data is None:
            raise web.HTTPNotFound(text="Full workout unavailable. Reopen Training to check for changes.")
        return web.json_response(data)

    async def api_hevy_equipment(request: web.Request) -> web.Response:
        """The Hevy machine map for the dashboard editor.

        Global rather than guild-scoped: the catalogue is shared across every
        linked account and the equipment vocabulary is server-wide. Populated
        by the poll's daily template fetch, so a fresh install shows an empty
        list until the first linked account syncs."""
        return web.json_response({"rows": [
            {
                "template_id": r["template_id"],
                "hevy_title": r["hevy_title"],
                "equipment": r["equipment"],
                "muscle_group": r["muscle_group"],
                "is_custom": bool(r["is_custom"]),
                "overridden": bool(r["overridden"]),
            }
            for r in db.hevy_equipment_map_all()
        ]})

    async def api_hevy_equipment_set(request: web.Request) -> web.Response:
        """Override (or reset) where one Hevy exercise's lifts are filed.

        Affects imports from now on — including edits replayed by the events
        sync — and deliberately does not re-file lifts already imported; that
        is a one-shot-migration decision, not a dashboard side effect."""
        try:
            body = await request.json()
            template_id = str(body["template_id"]).strip()
        except Exception:
            raise web.HTTPBadRequest(text="template_id required")
        equipment = str(body.get("equipment") or "").strip()
        value = db.hevy_equipment_map_set(
            template_id, equipment or None, _actor(request),
        )
        if value is None:
            raise web.HTTPNotFound(text="unknown template id")
        return web.json_response({"ok": True, "equipment": value})

    async def logo(_request: web.Request) -> web.Response:
        # Unauthenticated so it works as the favicon on the login page too.
        return web.Response(
            text=LOGO_SVG, content_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    async def health(request: web.Request) -> web.Response:
        """Liveness, deliberately NOT "is the Discord bot connected".

        The supervisor staying up while the bot is down is the normal, intended
        state during setup and reconfiguration, and it is exactly when the
        container must keep running so the operator can fix it. Alerting that
        wants the stricter test can ask for ``?require_worker=1``.
        """
        if request.query.get("require_worker") in ("1", "true", "yes"):
            state = supervisor.status()["state"] if supervisor is not None else None
            if state != "running":
                return web.Response(
                    text=f"bot not running (state={state})", status=503,
                )
        return web.Response(text="ok")

    async def profile(request: web.Request) -> web.Response:
        body = await _json_body(request)
        personal.bind(db, str(body.get("key", "")))
        return web.json_response({"ok": True})

    def _uid() -> int:
        uid = _owner()
        if uid is None:
            raise web.HTTPConflict(text="Choose your personal profile first.")
        return uid

    def _summary(uid, tz):
        data = personal.summary(db, uid, tz)
        data["strava"] = personal_strava.status(db, uid)
        data["workout_groups"] = personal_workouts.groups(data)
        data["hevy_review"] = personal_workouts.hevy_review(data)
        data["phone"] = personal_phone.status(db, uid)
        return data

    async def me(request: web.Request) -> web.Response:
        uid = _owner()
        if uid is None:
            return web.json_response({"profiles": await asyncio.to_thread(personal.candidates, db)})
        data = await asyncio.to_thread(_summary, uid, _display_tz())
        data["scale"] = scale.status()
        data["worker"] = supervisor.status()["state"] if supervisor else "not_configured"
        return web.Response(text=await asyncio.to_thread(json.dumps, data), content_type="application/json")

    async def log(request: web.Request) -> web.Response:
        body = await _json_body(request)
        limit = settings.current()["MAX_WEIGHT_KG"] if settings else 500
        personal.mutate(db, _uid(), _display_tz(), body, limit)
        return web.json_response({"ok": True})

    async def scale_action(request: web.Request) -> web.Response:
        _uid()
        body = await _json_body(request)
        action = body.get("action")
        url, token = body.get("url"), body.get("token", "")
        if action == "sync":
            result = await scale.sync(body.get("days"))
        elif action == "discover":
            result = {"sensors": await scale.discover(url, token)}
        elif action == "link":
            result = await scale.link(url, token, body.get("entity", ""))
        elif action == "unlink":
            result = await scale.unlink()
        else:
            raise web.HTTPBadRequest(text="Unknown scale action.")
        return web.json_response(result)

    async def strava_sync(request: web.Request) -> web.Response:
        _need_settings()
        count = await personal_strava.sync(db, settings, _uid())
        return web.json_response({"count": count})

    async def phone_settings(request: web.Request) -> web.Response:
        if request.method == "GET":
            return web.json_response(personal_phone.status(db, _uid()))
        body = await _json_body(request)
        if uploading.locked():
            raise web.HTTPConflict(text="An import is running. Try again when it finishes.")
        return web.json_response(personal_phone.configure(
            db, _uid(), body.get("action"), body.get("address", "")))

    async def health_upload(request: web.Request) -> web.Response:
        # The only session-free action is a POST to the named phone route.
        # Check the secret before reading any body. Never accept URL keys.
        phone = request.match_info.route.name == "phone-ingest"
        uid = _owner()
        if phone and (not _claimed() or uid is None or not personal_phone.authorized(
                db, uid, request.headers.get("Authorization", ""))):
            raise web.HTTPUnauthorized(text="Check the Authorization header in your webhook.")
        if uid is None:
            raise web.HTTPConflict(text="Choose your personal profile first.")
        if uploading.locked():
            raise web.HTTPTooManyRequests(text="Import in progress.", headers={"Retry-After": "2"})
        limit = (64 if phone else 16) * 1024**2
        if (request.content_length or 0) > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
        if request.headers.get("Content-Encoding", "identity") != "identity":
            raise web.HTTPUnsupportedMediaType(text="Send uncompressed JSON.")
        async with uploading:
            try:
                async with asyncio.timeout(60):
                    raw = await request.clone(client_max_size=limit + 1).read()
            except TimeoutError:
                raise web.HTTPRequestTimeout(text="Upload timed out.") from None
            except web.HTTPRequestEntityTooLarge:
                return web.json_response({"error": "Use smaller batches or a shorter date range."},
                                         status=413)
            try:
                body = await asyncio.to_thread(json.loads, raw)
            except (ValueError, RecursionError):
                raise web.HTTPBadRequest(text="Invalid JSON.") from None
            del raw
            if not isinstance(body, dict):
                raise web.HTTPBadRequest(text="Expected a JSON object.")
            if phone and body.get("test") is True and body.get("schema") == personal_phone.SCHEMA:
                personal_phone.record(db, uid, None)
                return web.json_response({"ok": True, "test": True})
            result = await asyncio.to_thread(personal_health.ingest, db, uid, body)
            if phone:
                personal_phone.record(db, uid, result, workouts=body.get("workouts"))
                # AFHD retries a whole page on non-2xx. A permanently bad
                # reading must not block the remaining types and later pages.
                # Counts stay private and accumulate across subsequent pages.
                skipped = any(result.get(k) for k in ("rejected", "rejected_samples", "rejected_routes"))
                return web.json_response({"ok": True, "warning": "Check skipped records in Gym Journal."}
                                         if skipped else {"ok": True})
            return web.json_response(result)

    async def health_summary(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(health_history.read, db, _uid(), _display_tz()))

    async def health_coverage(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(personal_coverage.inventory, db, _uid(), _display_tz()))

    async def health_audit(request: web.Request) -> web.Response:
        if auditing.locked():
            raise web.HTTPConflict(text="Another check is running.")
        async with auditing:
            return web.json_response(await asyncio.to_thread(personal_audit.report, db, _uid(), _display_tz()))

    async def health_day(request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(
            personal_health.day_detail, db, _uid(), _display_tz(),
            request.query.get("date"), request.query.get("page", "1")))

    async def route_points(request: web.Request) -> web.Response:
        uid, rid = _uid(), request.match_info["rid"]
        points = await asyncio.to_thread(personal_apple.get_route, db, uid, rid)
        if points is None:
            raise web.HTTPNotFound(text="Route unavailable.")
        info = await asyncio.to_thread(
            personal_route_details.details, db, uid, rid, include_heart=request.query.get("check") != "1",
        )
        payload = {"route": points, **(info or {}), "satellite_provider": personal_maps.provider(settings)}
        return web.Response(text=await asyncio.to_thread(json.dumps, payload), content_type="application/json")

    async def satellite(request: web.Request) -> web.Response:
        _uid()
        return await personal_maps.satellite(request, settings)

    async def asset(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in {
            "style.css", "ui.js", "fitness.js", "app.js", "hevy.js", "hevy.css", "route-check.js",
            "hevy-workout.js", "hevy-workout.css",
            "apple-import.js", "phone.js", "routes.js", "track.js", "street-map.js",
            "routes.css", "route-stats.js", "mapbox-logo.svg", "health.js", "health.css", "audit.js",
        }:
            raise web.HTTPNotFound()
        return web.FileResponse(STATIC / name)

    def _private_headers(resp):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
            "img-src 'self' https://tile.openstreetmap.org https://tiles.maps.eox.at",
        )

    @web.middleware
    async def security(request: web.Request, handler):
        try:
            if request.path.startswith("/api/"):
                if request.app is app and request.match_info.route.name != "phone-ingest":
                    _require(request)
                if request.method == "POST" and request.content_type != "application/json":
                    raise web.HTTPUnsupportedMediaType(text="Send JSON.")
            resp = await handler(request)
        except web.HTTPException as exc:
            _private_headers(exc)
            raise
        except ValueError as exc:
            resp = web.json_response({"error": str(exc)}, status=400)
        _private_headers(resp)
        return resp

    app = web.Application(middlewares=[security])
    # Both servers share the key checks and upload lock. The tunnel origin
    # has no session, dashboard, login, health check, or other API routes.
    receiver = web.Application(middlewares=[security], handler_args={"auto_decompress": False})
    receiver.router.add_post(personal_phone.UPLOAD_PATH, health_upload, name="phone-ingest")
    app[PHONE_RECEIVER] = receiver
    app.cleanup_ctx.append(poll_scale)
    app.cleanup_ctx.append(personal_maps.open_tiles)
    app.add_routes([
        web.get("/login", login_get), web.post("/login", login_post),
        web.post("/logout", logout_post),
        web.get("/setup", setup_get), web.post("/setup", setup_post),
        web.get("/logo.svg", logo), web.get("/healthz", health),
        web.get("/static/{name}", asset), web.get("/", index),
        *(web.get(f"/{slug}", index) for slug in DASHBOARD_TABS),
        web.get("/api/me", me), web.post("/api/profile", profile),
        web.post("/api/log", log), web.post("/api/scale", scale_action),
        web.post("/api/strava/sync", strava_sync),
        web.post("/api/apple/import", health_upload),
        web.post(personal_phone.UPLOAD_PATH, health_upload, name="phone-ingest"),
        web.get("/api/apple/phone", phone_settings),
        web.post("/api/apple/phone", phone_settings),
        web.get("/api/apple/routes/{rid}", route_points),
        web.get("/api/maps/satellite/{z}/{x}/{y}", satellite, allow_head=False),
        web.get("/api/health", health_summary),
        web.get("/api/health/coverage", health_coverage),
        web.get("/api/health/audit", health_audit, allow_head=False),
        web.get("/api/health/day", health_day),
        web.get("/api/settings", api_settings), web.post("/api/settings", api_settings_set),
        web.post("/api/settings/apply", api_settings_apply),
        web.get("/api/settings/timezones", api_timezones),
        web.post("/api/worker", api_worker),
        web.post("/api/password", api_password),
        web.get("/api/hevy/overview", api_hevy_overview),
        web.post("/api/hevy/scale-volume", api_hevy_scale_volume),
        web.get("/api/hevy/workouts/{key}", api_hevy_workout),
        web.post("/api/hevy/workouts/{key}/volume", api_hevy_volume),
        web.get("/api/hevy/equipment", api_hevy_equipment),
        web.post("/api/hevy/equipment/set", api_hevy_equipment_set),
    ])
    return app


async def start_server(
    app: web.Application, host: str, port: int
) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    return runner


LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">
<rect width="40" height="40" rx="12" fill="#6ce4bf"/>
<path fill="none" stroke="#0c2a22" stroke-width="3" stroke-linecap="round"
 stroke-linejoin="round" d="M6 21h7l4-11 6 20 4-9h7"/>
</svg>"""


LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Gym Journal — Sign in</title>
<meta name="theme-color" content="#0b0e14">
<link rel="icon" type="image/svg+xml" href="/logo.svg">
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{font-family:'Inter',system-ui,-apple-system,sans-serif;margin:0;min-height:100dvh;
display:flex;align-items:center;justify-content:center;color:#e6edf3;
background:radial-gradient(1200px 600px at 50% -10%,#1b3531 0%,#0b0e14 55%)}
.card{background:rgba(22,27,34,.7);backdrop-filter:blur(12px);
border:1px solid rgba(255,255,255,.08);border-radius:18px;
padding:2.5rem 2.25rem;width:min(340px,calc(100vw - 2rem));
box-shadow:0 24px 60px rgba(0,0,0,.5)}
.brand{display:flex;align-items:center;gap:.7rem;margin-bottom:1.75rem}
.brand img{width:44px;height:44px}
.brand b{font-size:1.25rem;background:linear-gradient(90deg,#63cfae,#64cbb0);
-webkit-background-clip:text;background-clip:text;color:transparent}
label{font-size:.78rem;color:#8b949e;text-transform:uppercase;letter-spacing:.05em}
input{width:100%;padding:.7rem .8rem;margin:.4rem 0 1.1rem;font-size:1rem;
background:#0d1117;border:1px solid #30363d;border-radius:10px;color:#e6edf3}
input:focus{outline:none;border-color:#6ce4bf;box-shadow:0 0 0 3px #6ce4bf33}
.remember{display:flex;align-items:flex-start;gap:.65rem;margin:-.15rem 0 1.1rem;
font-size:.82rem;line-height:1.3;color:#c9d1d9;text-transform:none;letter-spacing:0}
.remember input{width:auto;margin:.05rem 0 0;accent-color:#818cf8;flex:0 0 auto}
.remember small{display:block;margin-top:.15rem;color:#6e7681;font-size:.72rem}
button{width:100%;padding:.75rem;border:0;border-radius:10px;font-size:1rem;
font-weight:600;cursor:pointer;color:#fff;
background:#6ce4bf;color:#09241e}
button:hover{filter:brightness(1.08)}
button:focus-visible,input:focus-visible{outline:2px solid #67e8f9;outline-offset:2px}
.err{color:#f85149;margin:0 0 .75rem;font-size:.88rem}
.sub{color:#6e7681;font-size:.78rem;margin-top:1.25rem;text-align:center}
@media (prefers-color-scheme:light){
  :root{color-scheme:light}
  body{color:#18212b;background:radial-gradient(1200px 600px at 50% -10%,#dbeafe 0%,#f6f8fb 58%)}
  .card{background:rgba(255,255,255,.82);border-color:#cbd5e1;box-shadow:0 24px 60px #64748b33}
  label,.sub{color:#52606d}.remember{color:#334155}.remember small{color:#64748b}
  input{color:#18212b;background:#fff;border-color:#94a3b8}
}
</style></head><body>
<form class="card" method="post" action="/login">
<div class="brand"><img src="/logo.svg" alt=""><b>Gym Journal</b></div>
<label for="password">Password</label>
<input id="password" type="password" name="password" autofocus autocomplete="current-password" required>
<label class="remember"><input type="checkbox" name="remember" value="1">
<span>Keep me signed in for 30 days<small>Use only on a trusted device</small></span></label>
<!--ERR-->
<button type="submit">Sign in</button>
<p class="sub">Your private training log</p>
</form></body></html>"""


# Shown once, on a brand-new install, until someone sets a password. Reuses
# LOGIN_HTML's stylesheet so the two pages are visually identical.
SETUP_HTML = LOGIN_HTML.replace(
    "<title>Gym Journal — Sign in</title>",
    "<title>Gym Journal — Set up</title>",
).replace(
    """<form class="card" method="post" action="/login">
<div class="brand"><img src="/logo.svg" alt=""><b>Gym Journal</b></div>
<label for="password">Password</label>
<input id="password" type="password" name="password" autofocus autocomplete="current-password" required>
<label class="remember"><input type="checkbox" name="remember" value="1">
<span>Keep me signed in for 30 days<small>Use only on a trusted device</small></span></label>
<!--ERR-->
<button type="submit">Sign in</button>
<p class="sub">Your private training log</p>
</form></body></html>""",
    """<form class="card" method="post" action="/setup">
<div class="brand"><img src="/logo.svg" alt=""><b>Gym Journal</b></div>
<p class="sub" style="margin:0 0 1.25rem;text-align:left;color:#8b949e">
Choose a password to secure this dashboard. You'll use it every time you sign
in.</p>
<label for="password">New password</label>
<input id="password" type="password" name="password" autofocus autocomplete="new-password"
 minlength="12" required>
<label for="password2">Confirm password</label>
<input id="password2" type="password" name="password2" autocomplete="new-password"
 minlength="12" required>
<label class="remember"><input type="checkbox" name="remember" value="1">
<span>Keep me signed in for 30 days<small>Use only on a trusted device</small></span></label>
<!--ERR-->
<button type="submit">Set password</button>
<p class="sub">At least 12 characters. Until this is set, anyone who can reach
this page can claim this dashboard — keep the port off the public internet.</p>
</form></body></html>""",
)
