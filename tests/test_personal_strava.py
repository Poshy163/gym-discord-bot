"""No network requests or worker import are required to read Strava snapshots."""

import asyncio
import json
import threading
import time
from datetime import UTC, datetime, timedelta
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
        "duration_s": 1500, "elapsed_time_s": 1600, "distance_m": 5012.3,
    }]
    assert not personal_strava.status(db, OWNER + 1)["workouts"]
    saved = db.meta_get(personal_strava._key(OWNER))
    assert json.loads(saved)["workouts"][0]["strava_activity_id"] == "555"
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


def _session(db, activity_id, *, owner=OWNER, name="Park", when=None, distance=None):
    return db.cardio_session_add(
        owner, [{"activity": "Run", "minutes": 15, "level": None,
                 "incline_degrees": None, "speed": None}], "Easy",
        logged_at=when, strava_activity_id=activity_id, strava_name=name, strava_sport_type="Run",
        strava_distance_m=distance, strava_moving_time_s=900,
        strava_url="https://example.test/private", strava_average_heartrate=150,
    )


def test_existing_cardio_summaries_do_not_expose_link_details(gym):
    db, settings = gym
    _link(db, settings)
    session_id = _session(db, 444)
    state = personal_strava.status(db, OWNER)
    assert not state["last_synced_at"] and state["workouts"][0]["title"] == "Park"
    assert state["workouts"][0]["cardio_session_id"] == session_id
    assert state["workouts"][0]["distance_m"] is None
    assert "private" not in json.dumps(state) and "heartrate" not in json.dumps(state)
    strava_client.requests.get.assert_not_called()


def test_refresh_keeps_all_local_links_and_matches_only_exact_ids(gym):
    db, settings = gym
    _link(db, settings)
    start = datetime(2026, 3, 1, 10, tzinfo=UTC)
    for day in range(1, 103):
        _session(db, day, when=start - timedelta(days=day), name=f"Run {day}")
    matched = _session(db, 555, name="Old title", when=start - timedelta(minutes=1))
    different = _session(db, 556, name="Morning run", when=start, distance=0)
    _session(db, 555, owner=OWNER + 1, name="Other owner", when=start)
    _session(db, None, name="Manual", when=start)
    assert asyncio.run(personal_strava.sync(db, settings, OWNER)) == 1
    state = personal_strava.status(db, OWNER)
    workouts = state["workouts"]
    assert len(workouts) == 104 and state["last_synced_at"]
    assert workouts[0]["cardio_session_id"] == matched
    assert workouts[0]["title"] == "Morning run" and workouts[0]["distance_m"] == 5012.3
    assert workouts[1]["cardio_session_id"] == different and workouts[1]["distance_m"] == 0
    assert workouts[2]["distance_m"] is None
    assert workouts[-1]["title"] == "Run 102"
    assert "strava_activity_id" not in json.dumps(state)
    assert db.cardio_session_unlink_strava(OWNER, 555)
    assert "cardio_session_id" not in personal_strava.status(db, OWNER)["workouts"][0]
    strava_client.requests.get.assert_called_once()


def test_legacy_cache_and_large_integer_string_ids(gym):
    db, settings = gym
    _link(db, settings)
    activity_id = 2**53 + 1
    first = _session(db, activity_id, distance=500)
    second = _session(db, activity_id - 1, distance=900)
    summary = {"activity": "Run", "started_at": "2026-03-01T10:00:00Z",
               "duration_s": 900, "distance_m": 0}
    db.meta_set(personal_strava._key(OWNER), json.dumps({
        "linked_at": db.get_strava_account(OWNER)["linked_at"],
        "last_synced_at": "2026-03-02T00:00:00Z",
        "workouts": [
            {**summary, "title": "First", "strava_activity_id": activity_id},
            {**summary, "title": "Repeat", "strava_activity_id": str(activity_id)},
            {**summary, "title": "Second", "strava_activity_id": str(activity_id - 1),
             "distance_m": None},
            {**summary, "title": "Legacy"},
            {**summary, "title": "Also legacy"},
        ],
    }))
    state = personal_strava.status(db, OWNER)
    assert [(w["title"], w.get("cardio_session_id")) for w in state["workouts"]] == [
        ("First", first), ("Second", second), ("Legacy", None), ("Also legacy", None),
    ]
    assert [w["distance_m"] for w in state["workouts"][:2]] == [0, 900]
    assert "strava_activity_id" not in json.dumps(state)
    strava_client.requests.get.assert_not_called()


@pytest.mark.parametrize(("status", "body", "expected"), [
    (401, None, "access token (401)"),
    (429, None, "request limit was reached (429)"),
    (403, None, "denied access to workouts (403)"),
    (403, {"errors": [{"resource": "Athlete", "field": "Status", "code": "Inactive"}]},
     "denied access to workouts (403)"),
    (403, {"message": "secret", "errors": [
        {"resource": "Application", "field": "Status", "code": "Inactive", "extra": "secret"},
    ]}, "API application is inactive (403)"),
])
def test_read_errors_are_actionable_without_exposing_details_or_losing_cache(
    gym, status, body, expected,
):
    db, settings = gym
    _link(db, settings)
    asyncio.run(personal_strava.sync(db, settings, OWNER))
    prior = personal_strava.status(db, OWNER)
    reply = strava_client.requests.get.return_value
    reply.status_code = status
    reply.raise_for_status.side_effect = strava_client.requests.HTTPError(
        "secret request URL", response=reply,
    )
    if body is None:
        reply.json.side_effect = ValueError("secret response")
    else:
        reply.json.return_value = body
    with pytest.raises(ValueError) as error:
        asyncio.run(personal_strava.sync(db, settings, OWNER))
    assert expected in str(error.value)
    assert "secret" not in str(error.value)
    assert personal_strava.status(db, OWNER) == prior
    strava_client.requests.post.assert_not_called()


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
