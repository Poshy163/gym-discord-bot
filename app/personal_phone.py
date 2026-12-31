"""An upload-only credential scoped to the selected personal journal."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime
from urllib.parse import urlsplit

from .db import Database

SCHEMA = "open-health-export/v1"
UPLOAD_PATH = "/api/apple/ingest"


def _key(uid: int) -> str:
    return f"personal_phone_v1:{uid}"


def _digest(secret: str) -> str:
    return hashlib.sha256(b"phone-v1:" + secret.encode("utf-8")).hexdigest()


def _load(db: Database, uid: int) -> dict:
    value = db.meta_get(_key(uid))
    return json.loads(value) if value else {}


def status(db: Database, uid: int) -> dict:
    state = _load(db, uid)
    # Several HealthKit IDs can point to a single journal entry. Both counts
    # use owner-prefixed indexes and never read or decompress GPS coordinates.
    with db._conn() as conn:
        linked, saved = conn.execute("""
            SELECT (SELECT count(DISTINCT workout_id) FROM apple_health_phone_id WHERE user_id=?),
                   (SELECT count(*) FROM apple_health_route WHERE user_id=?)
        """, (uid, uid)).fetchone()
    return {
        "enabled": bool(state.get("digest")),
        "path": UPLOAD_PATH,
        "url": state.get("url"),
        "skipped": state.get("skipped", 0),
        "created_at": state.get("created_at"),
        "tested_at": state.get("tested_at"),
        "last_sync": state.get("last_sync"),
        "linked_workouts": linked,
        "saved_routes": saved,
        "last_workout_batch": state.get("last_workout_batch"),
        "skipped_routes": state.get("skipped_routes", 0),
    }


def _https_url(address: str) -> str:
    """Display a user-supplied receiver URL. Never contact it from the server."""
    if not isinstance(address, str) or len(address) > 350:
        raise ValueError("Enter an HTTPS hostname.")
    address = address.strip()
    if not address:
        return ""
    parsed = urlsplit(address if "://" in address else "https://" + address)
    if (parsed.scheme != "https" or not parsed.hostname
            or not re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]+)?", parsed.netloc)
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in parsed.hostname.split("."))
            or parsed.path not in ("", "/", UPLOAD_PATH) or parsed.query or parsed.fragment
            or parsed.port == 0):
        raise ValueError("Use an HTTPS hostname without credentials, query or extra path.")
    return "https://" + parsed.netloc.lower() + UPLOAD_PATH


def configure(db: Database, uid: int, action: str, address: str = "") -> dict:
    current = _load(db, uid)
    if action == "address":
        current["url"] = _https_url(address)
        db.meta_set(_key(uid), json.dumps(current))
        return status(db, uid)
    if action == "disconnect":
        db.meta_set(_key(uid), json.dumps({"url": current.get("url")}))
        return {"enabled": False}
    if action not in ("create", "rotate"):
        raise ValueError("Choose an iPhone sync action.")
    if action == "create" and current.get("digest"):
        raise ValueError("An upload key already exists. Refresh Settings to replace it.")
    secret = secrets.token_urlsafe(32)
    db.meta_set(_key(uid), json.dumps({
        "url": current.get("url"),
        "digest": _digest(secret),
        "created_at": datetime.now(UTC).isoformat(),
    }))
    # This is the only response that ever contains the credential.
    return {"enabled": True, "authorization": "Bearer " + secret}


def authorized(db: Database, uid: int, header: str) -> bool:
    scheme, _, secret = header.partition(" ")
    if scheme.lower() != "bearer" or len(secret) != 43 or not secret.isascii():
        return False
    return hmac.compare_digest(_digest(secret), _load(db, uid).get("digest", ""))


def record(db: Database, uid: int, result: dict | None, *, workouts: list | None = None) -> None:
    """Store only aggregate feedback. A connectivity test never creates a workout."""
    state = _load(db, uid)
    if not state.get("digest"):
        return
    now = datetime.now(UTC).isoformat()
    if result is None:
        state["tested_at"] = now
    else:
        state["skipped"] = state.get("skipped", 0) + sum(
            result.get(name, 0) for name in ("rejected", "rejected_samples", "rejected_routes")
        )
        state["last_sync"] = {"at": now, **{
            name: result.get(name, 0)
            for name in ("accepted", "duplicates", "routes", "rejected", "rejected_routes",
                         "samples", "repeated_samples", "rejected_samples")
        }}
        # A workout retry can include GPS without changing the saved track.
        # Keep this separate from subsequent metrics-only and test uploads.
        if workouts:
            skipped = result.get("rejected_routes", 0)
            state["skipped_routes"] = state.get("skipped_routes", 0) + skipped
            state["last_workout_batch"] = {
                "at": now,
                "workouts": len(workouts),
                "with_routes": sum(1 for row in workouts if isinstance(row, dict)
                                   and isinstance(row.get("route"), list) and row["route"]),
                "saved_routes": result.get("routes", 0),
                "skipped_routes": skipped,
                "skipped_workouts": result.get("rejected", 0),
            }
    db.meta_set(_key(uid), json.dumps(state))
