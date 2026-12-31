"""No network requests or worker import are required to read Strava snapshots."""

import asyncio
import json
import threading
import time
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import personal_strava, secretbox, strava_client, webui
from app.db import Database
from app.settings_service import SettingsService

OWNER = 10
ATHLETE = 123
LATER = int(time.time()) + 3600


def _link(db, settings, *, expires=LATER, athlete=ATHLETE):
    cfg = settings.current()
    key = cfg["STRAVA_FERNET_KEY"] or cfg["REVO_FERNET_KEY"]
    box = secretbox.SecretBox(key.encode(), None)
    db.link_strava_account(
        OWNER, athlete, box.seal("access-secret")[0], box.seal("refresh-secret")[0],
        expires, "read,activity:read_all", "Athlete name",
    )
    return box


@pytest.fixture
def gym(monkeypatch):
    db = Database(":memory:")
    box = secretbox.SecretBox.open_at(":memory:")
    secretbox.bootstrap_fernet(db, box, {})
    settings = SettingsService(db, box, {
        "STRAVA_CLIENT_ID": "123",
        "STRAVA_CLIENT_SECRET": "client-secret",
        "STRAVA_API_BASE": "https://www.api-v3.strava.com/api/v3/",
    })
    reply = Mock(status_code=200)
    reply.json.return_value = [{
        "id": 555, "athlete": {"id": ATHLETE}, "name": "Morning run",
        "sport_type": "Run", "start_date": "2026-03-01T10:00:00Z",
        "moving_time": 1500, "elapsed_time": 1600, "distance": 5012.3,
        "private": True, "description": "Personal notes", "average_heartrate": 152,
        "map": {"polyline": "sensitive-route"},
    }, {"id": 444, "athlete": {"id": ATHLETE + 1}, "name": "Someone else's run"}]
    monkeypatch.setattr(strava_client.requests, "get", Mock(return_value=reply))
    monkeypatch.setattr(strava_client.requests, "post", Mock(side_effect=AssertionError))
    yield db, settings
    db.close()


def test_only_manual_sync_fetches_and_only_safe_summary_fields_are_saved(gym):
    db, settings = gym
    _link(db, settings)
    assert personal_strava.status(db, OWNER)["workouts"] == []
    strava_client.requests.get.assert_not_called()
    assert asyncio.run(personal_strava.sync(db, settings, OWNER)) == 1
    state = personal_strava.status(db, OWNER)
    assert state["linked"] and state["last_synced_at"]
    assert state["workouts"] == [{
        "title": "Morning run", "activity": "Run", "started_at": "2026-03-01T10:00:00Z",
        "duration_s": 1500, "distance_m": 5012.3,
    }]
    assert not personal_strava.status(db, OWNER + 1)["workouts"]
    saved = db.meta_get(personal_strava._key(OWNER))
    for private in ("sensitive-route", "Personal notes", "secret", "heartrate", "Athlete name"):
        assert private not in saved
    strava_client.requests.get.assert_called_once()
    call = strava_client.requests.get.call_args
    assert call.args[0] == "https://www.api-v3.strava.com/api/v3/athlete/activities"
    assert call.kwargs["headers"]["Authorization"] == "Bearer access-secret"
    assert call.kwargs["params"]["per_page"] == 100
    assert abs(call.kwargs["params"]["after"] - (time.time() - 90 * 86400)) < 10
    strava_client.requests.post.assert_not_called()
    assert not db.list_strava_activity_imports(OWNER)
    assert db.get_strava_account(OWNER)["last_activity_id"] is None
    db.unlink_strava_account(OWNER)
    assert personal_strava.status(db, OWNER) == {
        "linked": False, "workouts": [], "last_synced_at": None,
    }
    _link(db, settings, athlete=ATHLETE + 1)
    assert not personal_strava.status(db, OWNER)["workouts"]


def test_existing_cardio_summaries_do_not_expose_link_details(gym):
    db, settings = gym
    _link(db, settings)
    db.cardio_session_add(
        OWNER, [{"activity": "Run", "minutes": 15, "level": None,
                 "incline_degrees": None, "speed": None}], "Easy",
        strava_activity_id=444, strava_name="Park", strava_sport_type="Run",
        strava_url="https://example.test/private", strava_average_heartrate=150,
    )
    state = personal_strava.status(db, OWNER)
    assert not state["last_synced_at"] and state["workouts"][0]["title"] == "Park"
    assert "private" not in json.dumps(state) and "heartrate" not in json.dumps(state)
    strava_client.requests.get.assert_not_called()


def test_refresh_rotates_encrypted_tokens_even_on_failure_and_keeps_cache(gym, monkeypatch):
    db, settings = gym
    settings.set("STRAVA_FERNET_KEY", secretbox.Fernet.generate_key().decode(), actor="owner")
    box = _link(db, settings)
    asyncio.run(personal_strava.sync(db, settings, OWNER))
    prior = personal_strava.status(db, OWNER)
    db.update_strava_tokens(OWNER, box.seal("old")[0], box.seal("rotate-me")[0], 0)
    fresh = strava_client.TokenSet("new-access", "new-refresh", LATER)
    rotate = Mock(return_value=fresh)
    monkeypatch.setattr(strava_client, "refresh_tokens", rotate)
    strava_client.requests.get.side_effect = OSError("secret response")
    with pytest.raises(ValueError, match="Could not read") as error:
        asyncio.run(personal_strava.sync(db, settings, OWNER))
    assert "secret" not in str(error.value)
    assert rotate.call_args.args[1] == "rotate-me"
    assert rotate.call_args.args[0].client_secret == "client-secret"
    account = db.get_strava_account(OWNER)
    assert box.open_secret(account["access_token_enc"]) == fresh.access_token
    assert box.open_secret(account["refresh_token_enc"]) == fresh.refresh_token
    assert account["expires_at"] == fresh.expires_at
    assert personal_strava.status(db, OWNER) == prior


def test_unlinked_disabled_or_undecryptable_accounts_do_not_send_requests(gym):
    db, settings = gym
    with pytest.raises(ValueError, match="no linked"):
        asyncio.run(personal_strava.sync(db, settings, OWNER))
    _link(db, settings)
    settings.set("STRAVA_DISABLED", "1", actor="owner")
    with pytest.raises(ValueError, match="disabled"):
        asyncio.run(personal_strava.sync(db, settings, OWNER))
    settings.set("STRAVA_DISABLED", "0", actor="owner")
    settings.set("STRAVA_FERNET_KEY", secretbox.Fernet.generate_key().decode(), actor="owner")
    with pytest.raises(ValueError, match="encryption"):
        asyncio.run(personal_strava.sync(db, settings, OWNER))
    strava_client.requests.get.assert_not_called()
    strava_client.requests.post.assert_not_called()


def test_overlapping_sync_and_cancellation_cannot_lose_a_rotating_token(gym, monkeypatch):
    db, settings = gym
    box = _link(db, settings, expires=0)
    started, finish = threading.Event(), threading.Event()

    def refresh(*_args):
        started.set()
        assert finish.wait(timeout=5)
        return strava_client.TokenSet("new-access", "new-refresh", LATER)

    monkeypatch.setattr(strava_client, "refresh_tokens", refresh)

    async def run():
        task = asyncio.create_task(personal_strava.sync(db, settings, OWNER))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            with pytest.raises(ValueError, match="already"):
                await personal_strava.sync(db, settings, OWNER)
            task.cancel()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert box.open_secret(db.get_strava_account(OWNER)["refresh_token_enc"]) == "new-refresh"


def test_strava_route_requires_login_and_profile_choice(gym):
    db, settings = gym
    _link(db, settings)

    async def run():
        app = webui.build_app(db=db, settings=settings, password="secret")
        async with TestClient(TestServer(app)) as client:
            route = "/api/strava/sync"
            assert (await client.post(route, json={})).status == 401
            await client.post("/login", data={"password": "secret"})
            assert (await client.post(route, json={})).status == 409
            await client.post("/api/profile", json={"key": str(OWNER)})
            strava_client.requests.get.assert_not_called()
            response = await client.post(route, json={"user_id": OWNER + 1})
            assert await response.json() == {"count": 1}
            me = await (await client.get("/api/me")).json()
            assert me["strava"]["workouts"][0]["title"] == "Morning run"
            assert "secret" not in json.dumps(me)
            strava_client.requests.get.assert_called_once()

    asyncio.run(run())
