"""Read one owner's Home Assistant scale into local SQLite.

The dashboard owns this task. It uses the existing encrypted link, measurement
ledger and scale parsers, even when there is no worker running.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from . import config, secretbox
from . import ha_client as ha
from .db import Database
from .settings_service import SettingsService

LOG = logging.getLogger(__name__)
_SESSION_SECONDS = 30 * 60


def _token_box(cfg: config.Config) -> secretbox.SecretBox:
    # Match ha_client's key precedence without installing secrets in os.environ.
    key = next((cfg[k] for k in reversed(secretbox.FERNET_KEYS) if cfg[k]), "")
    try:
        box = secretbox.SecretBox(key.encode(), None)
    except ValueError:
        raise ValueError("The Home Assistant encryption key is invalid.") from None
    if not box.available():
        raise ValueError("Home Assistant token encryption is unavailable.")
    return box


def _connection(cfg, server, url: str, token: str) -> ha.HAConfig:
    if cfg["HA_DISABLED"]:
        raise ValueError("Home Assistant is disabled in settings.")
    if not url or not isinstance(url, str) or not isinstance(token, str):
        raise ValueError("Enter a Home Assistant address and access token.")
    base = ha.normalize_base_url(url)
    if not base or "?" in base or "#" in base or config.bad_base_url(base):
        raise ValueError("Enter your Home Assistant address, including the port.")
    if token.strip():
        if problem := config.bad_access_token(token):
            raise ValueError(problem)
    else:
        # Never forward a stored token to an address supplied by the browser.
        if not server or base != ha.normalize_base_url(server["base_url"]):
            raise ValueError("Enter an access token for this Home Assistant address.")
        try:
            token = _token_box(cfg).open_secret(server["token_enc"])
        except secretbox.SecretBoxUnavailable:
            raise ValueError("Cannot decrypt the saved token. Check your key or reconnect.") from None
    return ha.config_for(base, token, verify_ssl=cfg["HA_VERIFY_SSL"])


async def _states(conn: ha.HAConfig, ignored) -> list[dict]:
    try:
        states = await asyncio.to_thread(ha.fetch_states, conn)
    except ha.HAAuthError:
        raise ValueError("Home Assistant rejected the access token.") from None
    except ha.HACertError:
        raise ValueError("Home Assistant's TLS certificate could not be verified.") from None
    except ha.HAError:
        # HA errors can contain response bodies, URL details or request headers.
        raise ValueError("Could not read the sensors from Home Assistant.") from None
    return [s for s in states if not any(
        part in str(s.get("entity_id") or "").lower() for part in ignored
    )]


def _weight_sensors(states: list[dict]) -> list[dict]:
    sensors = []
    for state in states:
        entity = str(state.get("entity_id") or "").lower()
        hit = ha.classify_entity(entity)
        if hit and hit[0] == ha.WEIGHT_KEY:
            name = (state.get("attributes") or {}).get("friendly_name") or entity
            sensors.append({"entity": entity, "name": str(name)})
    return sensors


async def _readings(conn, mine: dict, account, days: int, backfill: bool, explicit: bool):
    """Prefer the scale's measurement IDs. Fall back to HA state timestamps."""
    weight = mine[ha.WEIGHT_KEY]
    live = ha.build_reading(mine)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    history = ha.readings_from_history_attr(weight)
    if history:
        latest = history[-1]
        pending = ha.collapse_same_weight([
            r for r in history if r is latest or r["measured_at"] >= cutoff
        ])
        if live:
            if abs(live["weight_kg"] - pending[-1]["weight_kg"]) < 0.005:
                pending[-1] = ha.merge_live_metrics(pending[-1], live["metrics"])
            elif live["measured_at"] > latest["measured_at"]:
                pending.append(live)
        # A scale which starts publishing IDs must not re-import old readings
        # already saved by timestamp. It can still supply missing composition.
        through = ha.parse_ha_time(account["last_reading_at"])
        if through and not explicit:
            for entry in pending:
                if entry["measured_at"] <= through:
                    entry["metrics_only"] = True
        return pending, False

    pending = []
    history_failed = False
    if backfill:
        entity = weight["entity_id"]
        unit = (weight.get("attributes") or {}).get("unit_of_measurement") or ""
        try:
            series = await asyncio.to_thread(ha.fetch_history, conn, [entity], cutoff)
        except ha.HAError:
            # The recorder can be down while current states are still readable.
            history_failed = True
        else:
            rows = ha.history_for_entity(series, entity)
            for when, kg in ha.weight_history_from_states(rows, unit=unit):
                key = ha.reading_key(when)
                if when >= cutoff and (not live or key != live["key"]):
                    pending.append({"measured_at": when, "weight_kg": kg, "key": key})
    if live:
        last_at = ha.parse_ha_time(account["last_reading_at"])
        if (pending and pending[-1]["measured_at"] < live["measured_at"]
                and (not last_at or last_at <= pending[-1]["measured_at"])
                and abs(pending[-1]["weight_kg"] - live["weight_kg"]) < 0.005):
            # The recorder collapses restored states to the original time.
            # Keep the composition on that measurement, not the restart.
            pending[-1] = ha.merge_live_metrics(pending[-1], live["metrics"])
        else:
            live["check_replay"] = True
            pending.append(live)
    pending.sort(key=lambda item: item["measured_at"])
    return pending, history_failed


def _store(db: Database, uid: int, entries: list[dict], limit: float) -> tuple[int, int]:
    """Import oldest first, preserving corrections, deletions and protein targets."""
    new = metrics = 0
    now = datetime.now(timezone.utc)
    latest = db.get_latest_bodyweight(0, uid)
    last_at = ha.parse_ha_time(latest["recorded_at"]) if latest else None
    for entry in entries:
        kg, when, key = entry["weight_kg"], entry["measured_at"], entry["key"]
        if not math.isfinite(kg) or kg <= 0 or (limit > 0 and kg > limit):
            continue
        # A future timestamp would move the import cursor ahead of real readings.
        # ha.build_reading returns the Unix epoch when no timestamp is available.
        if not key or when > now or when <= datetime.fromtimestamp(0, timezone.utc):
            continue
        if entry.get("check_replay"):
            # Earlier recorder entries in this batch may have changed the
            # last saved weight. Compare only after those writes succeeded.
            guard = db.ha_get(uid)["last_weight_kg"]
            entry["metrics_only"] = guard is not None and abs(kg - guard) < 0.005
        # An explicit, wider history window can fill gaps from before the first
        # poll. Respect earlier timestamp-based imports even after a source change.
        already_seen = key.startswith("id:") and db.ha_reading_imported(uid, ha.reading_key(when))
        if not entry.get("metrics_only") and not already_seen and db.ha_mark_reading(uid, key):
            try:
                if not db.bodyweight_within(uid, when, _SESSION_SECONDS):
                    db.set_bodyweight(
                        0, uid, kg, recorded_at=when, home_assistant=True,
                        update_protein_target=last_at is None or when >= last_at,
                    )
                    new += 1
                    db.ha_note_reading(uid, kg, when)
            except Exception:
                db.ha_release_reading(uid, key)
                raise
        # A later poll can add previously absent composition. The DB requires
        # an existing weight at this exact instant, so deleted rows stay gone.
        payload = {
            k: (v["value"], v["unit"]) for k, v in (entry.get("metrics") or {}).items()
            if k != ha.WEIGHT_KEY
        }
        if payload:
            metrics += db.add_body_metrics(0, uid, payload, recorded_at=when)
    return new, metrics


class PersonalScale:
    """Serialize link changes, manual imports and automatic polls for one owner."""

    def __init__(self, db: Database, settings: SettingsService | None,
                 owner_id: Callable[[], int | None]) -> None:
        self.db = db
        self.settings = settings
        self.owner_id = owner_id
        self._lock = asyncio.Lock()
        self._error = ""

    def _config(self) -> config.Config:
        return self.settings.current() if self.settings else config.load()

    def _owner(self) -> int:
        uid = self.owner_id()
        if uid is None:
            raise ValueError("Choose your personal profile first.")
        return uid

    def status(self) -> dict:
        cfg = self._config()
        uid = self.owner_id()
        server = self.db.ha_server_get(uid) if uid is not None else None
        account = self.db.ha_get(uid) if uid is not None else None
        return {
            "linked": bool(server and account),
            "disabled": cfg["HA_DISABLED"],
            "url": server["base_url"] if server else "",
            "entity": (account["weight_entity"] or "") if account else "",
            "last_synced_at": account["last_synced_at"] if account else None,
            "poll_minutes": cfg["HA_POLL_MINUTES"],
            "backfill_days": cfg["HA_BACKFILL_DAYS"],
            "error": self._error,
        }

    async def discover(self, url: str, token: str = "") -> list[dict]:
        """List sensor names only. Save credentials only after a successful link."""
        async with self._lock:
            cfg = self._config()
            conn = _connection(cfg, self.db.ha_server_get(self._owner()), url, token)
            return _weight_sensors(await _states(conn, cfg["HA_IGNORE_ENTITIES"]))

    async def link(self, url: str, token: str = "", entity: str = "") -> dict:
        async with self._lock:
            uid, cfg = self._owner(), self._config()
            conn = _connection(cfg, self.db.ha_server_get(uid), url, token)
            encrypted, sealed = _token_box(cfg).seal(conn.token)
            if not sealed:
                raise ValueError("Home Assistant token encryption is unavailable.")
            states = await _states(conn, cfg["HA_IGNORE_ENTITIES"])
            sensors = _weight_sensors(states)
            entity = str(entity or "").strip().lower()
            if not entity and len(sensors) == 1:
                entity = sensors[0]["entity"]
            sensor = next((s for s in sensors if s["entity"] == entity), None)
            if not sensor:
                raise ValueError("Select a weight sensor from Home Assistant.")
            prefix = ha.person_prefix(entity)
            if self.db.ha_prefix_owner(prefix) not in (None, uid):
                raise ValueError("That sensor is linked to another profile.")
            if uid != self._owner():
                raise ValueError("The selected profile changed. Try again.")
            self.db.ha_server_set(uid, conn.base_url, encrypted)
            self.db.ha_link(uid, 0, prefix, entity, sensor["name"])
            return await self._import(uid, cfg, conn, states, None)

    async def unlink(self) -> dict:
        async with self._lock:
            uid = self._owner()
            self.db.ha_unlink(uid)
            self.db.ha_server_forget(uid)
            self._error = ""
            return self.status()

    async def sync(self, days: int | None = None) -> dict:
        if days is not None:
            if not str(days).isdecimal() or not 0 <= int(days) <= ha.MAX_BACKFILL_DAYS:
                raise ValueError(f"Enter a history window of 0 to {ha.MAX_BACKFILL_DAYS} days.")
            days = int(days)
        async with self._lock:
            uid, cfg = self._owner(), self._config()
            server = self.db.ha_server_get(uid)
            if not server or self.db.ha_get(uid) is None:
                raise ValueError("Link a Home Assistant scale first.")
            try:
                conn = _connection(cfg, server, server["base_url"], "")
                states = await _states(conn, cfg["HA_IGNORE_ENTITIES"])
                return await self._import(uid, cfg, conn, states, days)
            except ValueError as exc:
                self._error = str(exc)
                raise

    async def _import(self, uid, cfg, conn, states, days) -> dict:
        account = self.db.ha_get(uid)
        mine = ha.entities_for_prefix(states, account["entity_prefix"])
        if entity := account["weight_entity"]:
            # The selected sensor wins even when another source shares its prefix.
            selected = next((s for s in states if s.get("entity_id") == entity), None)
            if selected is None:
                raise ValueError("The linked weight sensor was not found.")
            mine[ha.WEIGHT_KEY] = selected
        if ha.WEIGHT_KEY not in mine:
            raise ValueError("The linked weight sensor was not found.")
        last_sync = ha.parse_ha_time(account["last_synced_at"])
        missed = timedelta(minutes=max(60, cfg["HA_POLL_MINUTES"] * 3))
        explicit = days is not None
        due = (explicit or not account["backfilled_at"] or not last_sync
               or datetime.now(timezone.utc) - last_sync > missed)
        days = min(cfg["HA_BACKFILL_DAYS"] if days is None else days, ha.MAX_BACKFILL_DAYS)
        entries, failed = await _readings(conn, mine, account, days, due and days > 0, explicit)
        if uid != self._owner():
            raise ValueError("The selected profile changed. Try again.")
        new, metrics = _store(self.db, uid, entries, cfg["MAX_WEIGHT_KG"])
        if not failed:
            self.db.ha_mark_synced(uid)
            if due and days > 0:
                self.db.ha_mark_backfilled(uid)
        self._error = "Home Assistant history was unavailable." if failed else ""
        return {**self.status(), "new": new, "metrics": metrics, "history_failed": failed}

    async def poll(self) -> None:
        """Run until the dashboard stops. Never enumerate other linked accounts."""
        clock = asyncio.get_running_loop().time
        last_attempt = None
        while True:
            try:
                status = self.status()
                if not status["linked"] or status["disabled"]:
                    last_attempt = None
                elif last_attempt is None or clock() - last_attempt >= 60 * status["poll_minutes"]:
                    last_attempt = clock()
                    await self.sync()
            except ValueError as exc:
                LOG.warning("Scale sync skipped: %s", exc)
            except Exception:
                self._error = "The scale could not sync. It will retry automatically."
                LOG.exception("Local scale sync failed")
            # Recheck local settings promptly even after a long interval was set.
            await asyncio.sleep(30)
