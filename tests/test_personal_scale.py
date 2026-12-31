"""Local scale integration tests. Only the Home Assistant HTTP calls are mocked."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import ha_client as ha
from app import secretbox, webui
from app.db import Database
from app.personal_scale import PersonalScale
from app.settings_service import SettingsService

URL = "http://homeassistant:8123"
TOKEN = ".".join(("a" * 20, "b" * 20, "c" * 20))
SENSOR = "sensor.owner_weight"
UID = 111
OTHER = 222


def _state(entity=SENSOR, weight=75, days=0, unit="kg", **attrs):
    return {
        "entity_id": entity,
        "state": str(weight),
        "attributes": {"unit_of_measurement": unit, **attrs},
        "last_changed": (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),
    }


@pytest.fixture
def scale(monkeypatch):
    db = Database(":memory:")
    box = secretbox.SecretBox.open_at(":memory:")
    secretbox.bootstrap_fernet(db, box, {})
    settings = SettingsService(db, box, {})
    monkeypatch.setattr(ha, "fetch_states", Mock(return_value=[_state()]))
    monkeypatch.setattr(ha, "fetch_history", Mock(return_value=[]))
    yield PersonalScale(db, settings, lambda: UID)
    db.close()


def test_discovery_and_link_store_only_the_selected_sensor(scale):
    states = [
        _state("sensor.other_weight", 123),
        _state(SENSOR, 70, friendly_name="My weight"),
        _state("sensor.owner_body_fat", 23, unit="%"),
        _state("sensor.owner_iphone_weight", 66),
        _state("light.kitchen", "on"),
    ]
    ha.fetch_states.return_value = states
    scale.settings.set("HA_IGNORE_ENTITIES", "iphone", actor="owner")
    found = asyncio.run(scale.discover(URL, TOKEN))
    assert found == [{"entity": "sensor.other_weight", "name": "sensor.other_weight"},
                     {"entity": SENSOR, "name": "My weight"}]
    assert scale.db.ha_server_get(UID) is None
    with pytest.raises(ValueError, match="Select"):
        asyncio.run(scale.link(URL, TOKEN))
    assert scale.db.ha_server_get(UID) is None
    result = asyncio.run(scale.link(URL + "/api/", TOKEN, SENSOR))
    assert result["url"] == URL and result["linked"] and result["entity"] == SENSOR
    assert result["new"] == result["metrics"] == 1
    assert scale.db.get_latest_bodyweight(0, UID)["weight_kg"] == 70
    assert scale.db.latest_body_metrics(UID)["body_fat_pct"]["value"] == 23
    assert scale.db.get_latest_bodyweight(0, OTHER) is None
    assert scale.db.ha_server_get(UID)["token_enc"] != TOKEN
    assert TOKEN not in json.dumps(result)
    assert not any(k in os.environ for k in secretbox.FERNET_KEYS)
    assert asyncio.run(scale.discover(URL)) == found
    assert ha.fetch_states.call_args.args[0].token == TOKEN
    assert asyncio.run(scale.sync())["new"] == 0


def test_existing_encrypted_link_works_without_a_worker_or_a_guild(scale, monkeypatch):
    # The old worker encrypted its tokens with the most specific key.
    key = secretbox.Fernet.generate_key().decode()
    scale.settings.set("HA_FERNET_KEY", key, actor="owner")
    with monkeypatch.context() as env:
        env.setenv("HA_FERNET_KEY", key)
        sealed = ha.encrypt_token(TOKEN)
    scale.db.ha_server_set(UID, URL, sealed)
    scale.db.ha_link(UID, 444, "owner", SENSOR)
    scale.db.ha_server_set(OTHER, "http://other-house", sealed)
    scale.db.ha_link(OTHER, 444, "other", "sensor.other_weight")
    scale.db.set_bodyweight(444, UID, 76, datetime.now(timezone.utc) - timedelta(days=3))
    result = asyncio.run(scale.sync())
    assert result["new"] == 1 and result["last_synced_at"]
    assert [r["weight_kg"] for r in scale.db.bodyweight_history(0, UID)] == [76, 75]
    assert ha.fetch_states.call_count == 1
    assert ha.fetch_states.call_args.args[0].token == TOKEN
    assert ha.fetch_states.call_args.args[0].base_url == URL
    assert not asyncio.run(scale.unlink())["linked"]
    assert scale.db.ha_server_get(UID) is None and scale.db.ha_get(UID) is None
    assert scale.db.ha_server_get(OTHER) and not scale.db.ha_get(OTHER)["last_synced_at"]
    assert len(scale.db.bodyweight_history(0, UID)) == 2
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 0


def test_invalid_link_preserves_existing_connection_and_never_forwards_token(scale):
    asyncio.run(scale.link(URL, TOKEN))
    ha.fetch_states.reset_mock()
    with pytest.raises(ValueError, match="access token"):
        asyncio.run(scale.discover("http://elsewhere:8123"))
    with pytest.raises(ValueError, match="access token"):
        asyncio.run(scale.link("http://elsewhere:8123", "", SENSOR))
    with pytest.raises(ValueError, match="address"):
        asyncio.run(scale.link("http://user:pass@homeassistant:8123", TOKEN))
    ha.fetch_states.assert_not_called()
    ha.fetch_states.side_effect = ha.HAAuthError(TOKEN)
    with pytest.raises(ValueError, match="rejected"):
        asyncio.run(scale.link("http://elsewhere", TOKEN))
    assert scale.status()["url"] == URL
    ha.fetch_states.side_effect = ha.HAError(TOKEN)
    with pytest.raises(ValueError, match="Could not read"):
        asyncio.run(scale.sync())
    assert TOKEN not in json.dumps(scale.status())


def test_no_contact_when_unselected_disabled_or_invalid_history_window(scale):
    unselected = PersonalScale(scale.db, scale.settings, lambda: None)
    assert not unselected.status()["linked"]
    with pytest.raises(ValueError, match="profile"):
        asyncio.run(unselected.link(URL, TOKEN))
    scale.settings.set("HA_DISABLED", "1", actor="owner")
    with pytest.raises(ValueError, match="disabled"):
        asyncio.run(scale.link(URL, TOKEN))
    for days in (-1, 91, "bad", 1.2):
        with pytest.raises(ValueError, match="window"):
            asyncio.run(scale.sync(days))
    ha.fetch_states.assert_not_called()


def test_attribute_history_keeps_metrics_and_honours_deletions(scale):
    now = datetime.now(timezone.utc)
    history = [
        {"measurement_id": "older", "timestamp": (now - timedelta(days=16)).isoformat(),
         "weight": 80},
        {"measurement_id": "first", "timestamp": (now - timedelta(seconds=15)).isoformat(),
         "weight": 75},
        {"measurement_id": "richer", "timestamp": now.isoformat(),
         "weight": 75, "body_fat": 20},
    ]
    ha.fetch_states.return_value = [_state(weight_history=history)]
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 1
    assert scale.db.latest_body_metrics(UID)["body_fat_pct"]["value"] == 20
    assert asyncio.run(scale.sync(30))["new"] == 1
    assert asyncio.run(scale.sync(30))["new"] == 0
    ha.fetch_history.assert_not_called()
    latest = scale.db.get_latest_bodyweight(0, UID)
    assert scale.db.delete_weighins_at(UID, [latest["recorded_at"]]) == 1
    assert asyncio.run(scale.sync(30))["new"] == 0
    assert scale.db.get_latest_bodyweight(0, UID)["weight_kg"] == 80
    assert not scale.db.latest_body_metrics(UID)


def test_recorder_retry_converts_imperial_and_preserves_newer_protein_target(scale):
    scale.db.protein_bw_link_set(UID, "owner", 2)
    ha.fetch_states.return_value = [_state(weight=165, unit="lb")]
    ha.fetch_history.side_effect = ha.HAError("down")
    result = asyncio.run(scale.link(URL, TOKEN))
    assert result["new"] == 1 and result["history_failed"]
    assert not result["last_synced_at"] and not scale.db.ha_get(UID)["backfilled_at"]
    ha.fetch_history.side_effect = None
    ha.fetch_history.return_value = [[_state(weight=176, days=2)]]
    result = asyncio.run(scale.sync())
    assert not result["error"] and result["new"] == 1 and result["last_synced_at"]
    assert [r["weight_kg"] for r in scale.db.bodyweight_history(0, UID)] == pytest.approx(
        [79.832, 74.843], abs=0.001,
    )
    assert scale.db.protein_goal_get(0, UID)["daily_target_g"] == 150
    assert asyncio.run(scale.sync())["new"] == 0
    assert ha.fetch_history.call_count == 2


def test_restarted_ha_debounce_and_sensor_glitches(scale):
    ha.fetch_states.return_value = [_state(days=2)]
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 1
    for value in ("unavailable", 75, "nan", "inf", -1, 6553.5):
        ha.fetch_states.return_value = [_state(weight=value)]
        assert asyncio.run(scale.sync())["new"] == 0
    ha.fetch_states.return_value = [_state(weight=74, days=-1)]
    assert asyncio.run(scale.sync())["new"] == 0
    ha.fetch_states.return_value = [_state(weight=76)]
    assert asyncio.run(scale.sync())["new"] == 1
    ha.fetch_states.return_value = [_state(weight=76.1)]
    assert asyncio.run(scale.sync())["new"] == 0
    assert len(scale.db.bodyweight_history(0, UID)) == 2


def test_recorder_backfill_checks_live_replay_against_the_last_saved_reading(scale):
    first = _state(weight=75, days=3)
    ha.fetch_states.return_value = [first]
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 1
    middle, live = _state(weight=76, days=2), _state(weight=75, days=1)
    ha.fetch_states.return_value = [live]
    ha.fetch_history.return_value = [[first, middle, live]]
    assert asyncio.run(scale.sync(7))["new"] == 2
    assert [r["weight_kg"] for r in scale.db.bodyweight_history(0, UID)] == [75, 76, 75]
    assert scale.db.ha_get(UID)["last_weight_kg"] == 75
    assert asyncio.run(scale.sync(7))["new"] == 0


def test_first_recorder_backfill_ignores_an_unchanged_live_restart(scale):
    prior, restart = _state(weight=75, days=1), _state(weight=75)
    ha.fetch_history.return_value = [[prior, restart]]
    ha.fetch_states.return_value = [restart, _state("sensor.owner_body_fat", 23, unit="%")]
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 1
    assert scale.db.get_latest_bodyweight(0, UID)["recorded_at"] == prior["last_changed"]
    assert scale.db.latest_body_metrics(UID)["body_fat_pct"]["recorded_at"] == prior["last_changed"]
    assert asyncio.run(scale.sync(7))["new"] == 0


def test_partial_recorder_history_cannot_hide_a_newer_known_change(scale):
    ha.fetch_states.return_value = [_state(weight=76, days=2)]
    assert asyncio.run(scale.link(URL, TOKEN))["new"] == 1
    live = _state(weight=75)
    ha.fetch_states.return_value = [live, _state("sensor.owner_body_fat", 23, unit="%")]
    ha.fetch_history.return_value = [[_state(weight=75, days=3)]]
    assert asyncio.run(scale.sync(7))["new"] == 2
    assert scale.db.latest_body_metrics(UID)["body_fat_pct"]["recorded_at"] == live["last_changed"]


def test_poll_and_manual_import_share_one_lock_and_stop_cleanly(scale):
    async def run():
        ha.fetch_states.return_value = [_state(days=1)]
        await scale.link(URL, TOKEN)
        ha.fetch_states.return_value = [_state(weight=74)]
        task = asyncio.create_task(scale.poll())
        try:
            await asyncio.gather(scale.sync(), scale.sync())
            assert [r["weight_kg"] for r in scale.db.bodyweight_history(0, UID)] == [75, 74]
            assert ha.fetch_states.call_count == 4
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_failed_write_leaves_the_measurement_retryable(scale, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(scale.db, "set_bodyweight", Mock(side_effect=RuntimeError("unavailable")))
        with pytest.raises(RuntimeError, match="unavailable"):
            asyncio.run(scale.link(URL, TOKEN))
    assert not scale.db.ha_get(UID)["last_reading_at"]
    assert asyncio.run(scale.sync())["new"] == 1


def test_scale_routes_work_on_a_fresh_private_profile_without_a_worker(scale):
    async def run():
        app = webui.build_app(db=scale.db, settings=scale.settings, password="secret")
        async with TestClient(TestServer(app)) as client:
            data = {"url": URL, "token": TOKEN, "action": "discover", "user_id": OTHER}
            assert (await client.post("/api/scale", json=data)).status == 401
            ha.fetch_states.assert_not_called()
            await client.post("/login", data={"password": "secret"})
            found = await (await client.post("/api/scale", json=data)).json()
            assert found["sensors"][0]["entity"] == SENSOR
            link = await client.post("/api/scale", json={**data, "action": "link"})
            assert (await link.json())["new"] == 1
            me = await (await client.get(f"/api/me?user_id={OTHER}")).json()
            assert me["scale"]["linked"] and me["weights"][0]["weight_kg"] == 75
            assert TOKEN not in json.dumps(me)
            assert not scale.db.ha_get(OTHER)
            assert not scale.db.get_latest_bodyweight(0, OTHER)
            result = await client.post("/api/scale", json={"action": "unlink"})
            assert not (await result.json())["linked"]

    asyncio.run(run())
