"""Authenticated weight journal and migration from the old operator dashboard."""

import asyncio
import hashlib
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import hevy_client, hevy_details, personal, webui
from app.db import Database
from app.parser import Lift
from app.secretbox import SecretBox
from app.settings_service import DbAuth, SettingsService

OWNER = 998877665544332211
OTHER = 887766554433221100
STAMP = datetime(2024, 7, 1, 7, 25, 0, 123456, tzinfo=timezone.utc)
TZ = ZoneInfo("Australia/Adelaide")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    database = Database(tmp_path / "journal.sqlite3")
    try:
        yield database
    finally:
        database.close()


@asynccontextmanager
async def _client(db, *, login=True, options=None):
    settings = SettingsService(db, SecretBox.open_at(":memory:"), options or {})
    assert not settings.current()["DISCORD_TOKEN"]
    app = webui.build_app(db=db, password="test", settings=settings, display_tz=TZ)
    async with TestClient(TestServer(app)) as client:
        if login:
            response = await client.post("/login", data={"password": "test"}, allow_redirects=False)
            assert response.status == 302
        yield client


async def _me(client):
    response = await client.get("/api/me")
    assert response.status == 200
    assert response.headers["Cache-Control"] == "no-store"
    return await response.json()


async def _log(client, action, *, expected=200, **data):
    response = await client.post("/api/log", json={"action": action, **data})
    assert response.status == expected, (action, data, await response.text())
    if expected == 200:
        assert (await response.json())["ok"] is True


def _points(data, metric):
    return next(row["points"] for row in data["metrics"] if row["key"] == metric)


def test_private_headers_also_cover_redirects_errors_and_unavailable_tracks(db):
    async def run():
        async with _client(db, login=False) as client:
            for request, status in [
                (lambda: client.get("/api/me"), 401),
                (lambda: client.post("/login", data={"password": "test"}, allow_redirects=False), 302),
                (lambda: client.get("/api/apple/routes/" + "f" * 32), 404),
            ]:
                response = await request()
                assert response.status == status
                assert response.headers["Cache-Control"] == "no-store"
                assert response.headers["Referrer-Policy"] == "no-referrer"

    asyncio.run(run())


@pytest.mark.parametrize("environment", [True, False])
def test_login_compares_unicode_passwords_as_utf8(db, environment):
    async def run():
        password = "journal-password-π"
        auth = DbAuth(db, {"WEBUI_PASSWORD": password}) if environment else None
        app = webui.build_app(db=db, password="" if environment else password, auth=auth)
        async with TestClient(TestServer(app)) as client:
            wrong = await client.post("/login", data={"password": "journal-password-λ"})
            assert wrong.status == 401
            right = await client.post("/login", data={"password": password}, allow_redirects=False)
            assert right.status == 302

    asyncio.run(run())


def test_login_throttle_uses_the_peer_independently_of_forwarded_headers(db):
    async def run():
        async with _client(db, login=False) as client:
            for i in range(webui.LOGIN_MAX_FAILS):
                response = await client.post("/login", data={"password": "wrong"},
                                             headers={"X-Forwarded-For": f"192.0.2.{i + 1}"})
                assert response.status == 401
            response = await client.post("/login", data={"password": "test"})
            assert response.status == 429 and response.headers["Retry-After"]

    asyncio.run(run())


def test_dashboard_assembles_history_off_the_event_loop(db, monkeypatch):
    threads = {}

    def track(module, method):
        original = getattr(module, method)

        def record(*args, **kwargs):
            threads[method] = threading.get_ident()
            return original(*args, **kwargs)

        monkeypatch.setattr(module, method, record)

    track(personal, "summary")
    track(webui.personal_strava, "status")
    track(webui.personal_workouts, "groups")

    async def run():
        async with _client(db) as client:
            assert (await _me(client))["workout_groups"] == []
            assert set(threads) == {"summary", "status", "groups"}
            assert threading.get_ident() not in threads.values()

    asyncio.run(run())


def test_legacy_lifts_are_counted_only_at_a_unique_hevy_start_without_relinking(db):
    def workout(key):
        db.hevy_mark_workout(OWNER, key)
        db.hevy_record_shape(OWNER, key, None, "Strength", STAMP.isoformat().replace("+00:00", "Z"), None)

    def counts():
        return [w["same_time_lifts"] for w in personal.summary(db, OWNER, TZ)["hevy"]["workouts"]]

    workout("old")
    legacy = Lift("squat", 70, raw="hevy:Squat")
    db.add_lifts(1, OWNER, "me", [legacy, legacy, Lift("squat", 80)], logged_at=STAMP)
    db.add_lifts(1, OTHER, "other", [legacy], logged_at=STAMP)
    db.add_lifts(1, OWNER, "me", [legacy], logged_at=STAMP, hevy_workout_id="linked")
    db.add_lifts(1, OWNER, "me", [legacy], logged_at=STAMP + timedelta(seconds=1))
    assert counts() == [2]
    assert db.hevy_get_import(OWNER, "old")["lifts_linked"] is None
    workout("second")
    assert counts() == [None, None]


def test_workout_details_are_private_local_and_stable_after_new_imports(db):
    url = "/api/hevy/workouts/"
    db.meta_set(personal.OWNER, str(OWNER))
    wid = "private-provider-id"
    for uid in (OWNER, OTHER):
        db.hevy_link(uid, 1, "private-credential")
        db.hevy_mark_workout(uid, wid)
        db.hevy_record_shape(uid, wid, None, "Upper body", STAMP.isoformat(), None)
    session = {
        "id": wid, "start_time": STAMP.isoformat(), "description": "private-journal-note",
        "end_time": (STAMP + timedelta(minutes=20)).isoformat(),
        "exercises": [{"title": "Press", "sets": [{"weight_kg": 40, "reps": 8, "rpe": 8.5},
                                                 {"weight_kg": 40, "reps": 8, "type": "failure"}]},
                      {"title": "Plank", "sets": [{"duration_seconds": 60}]}],
    }
    assert hevy_details.record(db, OWNER, wid, session, hevy_client.summarize_workout(session))
    foreign = personal.summary(db, OTHER, TZ)["hevy"]["workouts"][0]["detail_key"]

    async def run():
        async with _client(db, login=False) as client:
            assert (await client.get(url + foreign)).status == 401
        async with _client(db) as client:
            page = await _me(client)
            row, = page["hevy"]["workouts"]
            key = row["detail_key"]
            assert row["set_count"] == 3 and row["duration_s"] == 1200
            assert "private-" not in str(page)
            assert key != foreign
            assert (await client.get(url + foreign + "?user_id=" + str(OTHER))).status == 404
            assert (await client.get(url + wid)).status == 404
            async with TestClient(TestServer(client.app[webui.PHONE_RECEIVER])) as receiver:
                assert (await receiver.get(url + key)).status == 404
            db.hevy_mark_workout(OWNER, "new")
            db.hevy_record_shape(OWNER, "new", None, "Other", (STAMP + timedelta(days=1)).isoformat(), None)
            response = await client.get(url + key)
            assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
            body = await response.json()
            assert body["source"] == "hevy" and body["description"] == "private-journal-note"
            assert body["duration_s"] == 1200 and body["title"] == "Upper body"
            assert wid not in str(body) and "credential" not in str(body)
            press, plank = body["exercises"]
            assert press["sets"][1]["type"] == "failure" and press["sets"][0]["rpe"] == 8.5
            assert plank["sets"][0]["duration_seconds"] == 60
            db.hevy_retract_workout(OWNER, wid)
            assert (await client.get(url + key)).status == 404

    asyncio.run(run())


def test_confirmed_hevy_total_is_private_versioned_and_survives_repeat_polls(db):
    db.meta_set(personal.OWNER, str(OWNER))
    for uid in (OWNER, OTHER):
        db.hevy_link(uid, 1, "test")
        db.hevy_mark_workout(uid, "workout")
        db.hevy_record_shape(uid, "workout", None, "Training", STAMP.isoformat(), STAMP.isoformat())
    session = {
        "id": "workout", "updated_at": STAMP.isoformat(),
        "exercises": [
            {"title": "Chin Up", "exercise_template_id": "A", "sets": [{"weight_kg": 23, "reps": 6}]},
            {"title": "Press", "sets": [{"weight_kg": 10.5, "reps": 5}]},
        ],
    }
    templates = {"A": {"type": "bodyweight_assisted"}}

    def poll():
        assert hevy_details.record(db, OWNER, "workout", session,
                                   hevy_client.summarize_workout(session, templates), templates)

    poll()
    base = "/api/hevy/workouts/"
    own = base + personal.summary(db, OWNER, TZ)["hevy"]["workouts"][0]["detail_key"]
    other = base + personal.summary(db, OTHER, TZ)["hevy"]["workouts"][0]["detail_key"]
    url = own + "/volume"

    async def run():
        async with _client(db, login=False) as client:
            assert (await client.post(url, json={})).status == 401
        async with _client(db) as client:
            async def check(value, source):
                full = await (await client.get(own)).json()
                overview = await (await client.get("/api/hevy/overview")).json()
                row, = (r for r in overview["imports"] if r["user_id"] == str(OWNER))
                for obj in (full, row["stats"]):
                    assert obj["volume_kg"] == value and obj["volume_source"] == source
                assert not overview["posts"] and "volume_version" not in str(overview)
                return full["volume_version"]

            version = await check(52.5, "partial")
            payload = {"volume_version": version, "volume_kg": 386.7}
            async with TestClient(TestServer(client.app[webui.PHONE_RECEIVER])) as receiver:
                assert (await receiver.post(url, json=payload)).status == 404
            assert (await client.post(other + "/volume", json=payload)).status == 404
            for bad in [True, -1, 1e10, 1.23, "1", [], {}, float("nan")]:
                assert (await client.post(url, json=dict(payload, volume_kg=bad))).status == 400
            assert (await client.post(url, json={"volume_version": version})).status == 400
            saved = await client.post(url, json=payload)
            assert saved.status == 200 and saved.headers["Cache-Control"] == "no-store"
            assert (await saved.json())["volume_kg"] == 386.7
            poll()
            current = await check(386.7, "manual")
            assert current != version
            assert (await client.post(url, json=payload)).status == 400
            assert (await client.post(url, json={"volume_version": current, "volume_kg": None})).status == 200
            version = await check(52.5, "partial")
            assert (await client.post(url, json={"volume_version": version, "volume_kg": 0})).status == 200
            stale = await check(0, "manual")
            session["updated_at"] = (STAMP + timedelta(hours=1)).isoformat()
            session["description"] = "Hevy volume: 380.2 kg"
            db.hevy_record_shape(OWNER, "workout", None, "Training", STAMP.isoformat(), session["updated_at"])
            poll()
            await check(380.2, "note")
            assert (await client.post(url, json=dict(payload, volume_version=stale))).status == 400
            db.hevy_retract_workout(OWNER, "workout")
            assert (await client.post(url, json=payload)).status == 404

    asyncio.run(run())


def test_detail_fallback_keeps_order_and_never_mixes_users_manual_sets_or_ambiguous_times(db):
    db.meta_set(personal.OWNER, str(OWNER))
    for wid in ("old", "second"):
        db.hevy_mark_workout(OWNER, wid)
        db.hevy_record_shape(OWNER, wid, None, wid, STAMP.isoformat(), None)
    db.hevy_record_import(OWNER, "second", 4)
    squat = Lift("squat", 45, raw="hevy:Squat", reps=6)
    pull = Lift("pull up", 15, bodyweight_add=True, raw="hevy:Pull Up")
    db.add_lifts(1, OWNER, "me", [squat, squat, pull, squat], logged_at=STAMP, hevy_workout_id="second")
    db.add_lifts(1, OTHER, "someone", [pull], logged_at=STAMP, hevy_workout_id="second")
    db.add_lifts(1, OWNER, "me", [pull, Lift("manual", 33)], logged_at=STAMP)

    async def run():
        async with _client(db) as client:
            links = {w["title"]: "/api/hevy/workouts/" + w["detail_key"]
                     for w in (await _me(client))["hevy"]["workouts"]}
            assert (await (await client.get(links["old"])).json())["source"] == "missing"
            linked = await (await client.get(links["second"])).json()
            assert linked["source"] == "linked"
            a, b, c = linked["exercises"]
            assert a["title"] == c["title"] == "Squat" and len(a["sets"]) == 2
            assert len(c["sets"]) == 1 and c["sets"][0]["reps"] == 6
            assert b["kind"] == "bodyweight_weighted" and b["sets"][0]["reps"] is None
            db.hevy_record_shape(OWNER, "second", None, "second", (STAMP + timedelta(days=1)).isoformat(), None)
            legacy = await (await client.get(links["old"])).json()
            assert legacy["source"] == "legacy"
            assert [item["title"] for item in legacy["exercises"]] == ["Pull Up"]

    asyncio.run(run())


def test_phone_json_import_is_authenticated_and_local_to_the_owner(db):
    url = "/api/apple/import"
    payload = {"schema": "open-health-export/v1", "workouts": [{
        "type": "Running", "start": "2024-07-01T07:25:00+09:30",
        "end": "2024-07-01T08:25:00+09:30", "durationMin": 35,
        "distanceKm": 5.25, "avgHr": 139, "user_id": OTHER,
        "source": "Apple Watch", "weight_kg": 84, "id": "fca72782-ae0a-460c-9473-7ad7f400f029",
    }]}

    async def run():
        db.meta_set(personal.OWNER, str(OWNER))
        async with _client(db, login=False) as client:
            assert (await client.post(url, json=payload)).status == 401
        async with _client(db) as client:
            assert (await client.post(url, data=b"export.zip")).status == 415
            assert (await client.post(url, json={"workouts": []})).status == 400
            result = await client.post(url, json=payload)
            assert (await result.json())["accepted"] == 1
            repeat = await client.post(url, json=payload)
            assert (await repeat.json())["duplicates"] == 1
            data = await _me(client)
            assert not data["weights"] and not data["hevy"]["workouts"]
            assert db.apple_health_count(OTHER) == 0
            assert len(data["apple"]) == 1
            assert data["workout_groups"] == [{"apple": 0}]
            row = data["apple"][0]
            assert row["duration_s"] == 2100 and row["distance_m"] == 5250
            assert row["avg_heart_rate"] == 139 and row["source_name"] == "Apple Watch"
            assert "route" not in row and "weight_kg" not in row
            for module in ("apple-import", "phone", "routes", "health"):
                asset = await client.get(f"/static/{module}.js")
                assert asset.status == 200
                assert "javascript" in asset.content_type
            for module in ("worker", "file", "xml", "gpx"):
                assert (await client.get(f"/static/apple-{module}.js")).status == 404

    asyncio.run(run())


def test_fresh_journal_needs_no_discord_token_guild_or_worker(db):
    async def run():
        async with _client(db) as client:
            assert (await client.get("/healthz")).status == 200
            assert (await client.get("/weight")).status == 200
            assert personal.owner_id(db) == personal.LOCAL
            empty = await _me(client)
            assert empty["weights"] == [] and empty["goal"] is None
            assert empty["worker"] == "not_configured"
            assert not empty["scale"]["linked"] and not empty["hevy"]["linked"]
            assert "chat" not in empty["maintenance"]["reason"]
            await _log(client, "rename", name="  Local profile  ")
            await _log(client, "weight", weight_kg=75.25, metrics={
                "body_fat_pct": 18.3, "muscle_mass_kg": 52.41, "bmi": "",
            })
            await _log(client, "weight_goal", target_kg=72.5)
        # Rebuild the web app to check that identity and data are persisted.
        async with _client(db) as client:
            data = await _me(client)
            assert data["name"] == "Local profile"
            assert data["goal"] == 72.5
            assert len(data["weights"]) == 1
            row = data["weights"][0]
            assert row["weight_kg"] == 75.25
            assert _points(data, "body_fat_pct") == [[row["recorded_at"], 18.3]]
            assert _points(data, "muscle_mass_kg") == [[row["recorded_at"], 52.41]]
            assert _points(data, "bmi") == []
            assert db.latest_body_metrics(personal.LOCAL)["body_fat_pct"]["source"] == "manual"
            assert db.list_guilds() == []
            await _log(client, "weight_goal", target_kg="71")
            assert (await _me(client))["goal"] == 71
            await _log(client, "weight_goal", target_kg=None)
            assert (await _me(client))["goal"] is None
    asyncio.run(run())


def test_remembered_operator_cookie_cannot_choose_or_read_a_profile(db):
    db.set_bodyweight(10, OWNER, 77.1)
    old_cookie = "old-operator-session"
    digest = hashlib.sha256(old_cookie.encode()).hexdigest()
    db.web_session_add(digest, datetime.now(timezone.utc) + timedelta(days=2))
    assert db.web_session_valid(digest)

    async def run():
        async with _client(db, login=False) as client:
            headers = {"Cookie": f"{webui.SESSION_COOKIE}={old_cookie}"}
            assert (await client.get("/api/me", headers=headers)).status == 401
            assert (await client.get("/weight", headers=headers, allow_redirects=False)).status == 302
            for route, payload in (
                ("/api/profile", {"key": str(OWNER)}),
                ("/api/log", {"action": "weight", "weight_kg": 61}),
                ("/api/scale", {"action": "sync"}),
            ):
                assert (await client.post(route, json=payload, headers=headers)).status == 401
            assert personal.owner_id(db) is None
            assert len(db.bodyweight_history(0, OWNER)) == 1
    asyncio.run(run())


def test_choose_profile_once_and_reject_cross_profile_changes(db):
    db.set_bodyweight(10, OWNER, 72.51, STAMP)
    db.set_bodyweight(20, OTHER, 98.34, STAMP)
    other_row = db.bodyweight_history(0, OTHER)[0]["id"]
    db.add_body_metrics(20, OTHER, {"body_fat_pct": (29.7, "%")}, STAMP)
    db.bodyweight_goal_set(OTHER, "Someone else", 80.9)
    db.ha_server_set(OTHER, "http://other-house", "private-token")
    db.ha_link(OTHER, 20, "other", "sensor.other_weight")

    async def run():
        async with _client(db) as client:
            choices = await _me(client)
            assert set(choices) == {"profiles"}
            assert {p["key"] for p in choices["profiles"]} == {str(OWNER), str(OTHER)}
            assert all(set(p) == {"key", "name", "scale"} for p in choices["profiles"])
            assert "private-token" not in str(choices)
            await _log(client, "weight", weight_kg=77, expected=409)
            assert (await client.post("/api/profile", json={"key": "123"})).status == 400
            assert personal.owner_id(db) is None
            assert (await client.post("/api/profile", json={"key": str(OWNER)})).status == 200
            assert (await client.post("/api/profile", json={"key": str(OTHER)})).status == 400
            for action in ("weight", "weight_delete"):
                await _log(client, action, id=other_row, user_id=OTHER, weight_kg=62, expected=400)
            await _log(client, "weight_goal", user_id=OTHER, target_kg=70)
            await _log(client, "weight", user_id=OTHER, guild_id=20, weight_kg=71.9)
        async with _client(db) as client:
            assert personal.owner_id(db) == OWNER and personal.candidates(db) == []
            data = await (await client.get(f"/api/me?guild=20&user_id={OTHER}")).json()
            assert [w["weight_kg"] for w in data["weights"]] == [72.51, 71.9]
            assert data["goal"] == 70 and "profiles" not in data
            assert _points(data, "body_fat_pct") == []
            for hidden in ("private-token", "other-house", "other_weight", str(OTHER)):
                assert hidden not in str(data)
            assert db.bodyweight_goal_get(OTHER)["target_kg"] == 80.9
            assert [row["weight_kg"] for row in db.bodyweight_history(0, OTHER)] == [98.34]
            assert db.latest_body_metrics(OTHER)["body_fat_pct"]["value"] == 29.7
    asyncio.run(run())


def test_new_local_profile_can_leave_all_legacy_records_unselected(db):
    db.set_bodyweight(10, OWNER, 77.2, STAMP)

    async def run():
        async with _client(db) as client:
            assert (await client.post("/api/profile", json={"key": str(personal.LOCAL)})).status == 200
            assert (await _me(client))["weights"] == []
            await _log(client, "weight", weight_kg=69.8, recorded_at=STAMP.isoformat())
            assert db.get_latest_bodyweight(0, personal.LOCAL)["weight_kg"] == 69.8
            assert db.get_latest_bodyweight(0, OWNER)["weight_kg"] == 77.2
    asyncio.run(run())


def test_local_dates_and_offsets_normalise_to_one_chronological_timeline(db):
    async def run():
        async with _client(db) as client:
            # Adelaide has half-hour offsets in both summer and winter.
            await _log(client, "weight", weight_kg=70.1, recorded_at="2024-07-01T08:30")
            await _log(client, "weight", weight_kg=71.2, recorded_at="2024-01-01T08:30")
            await _log(client, "weight", weight_kg=69.5, recorded_at="2024-07-02T12:00:00+04:00")
            # A second spelling of the same instant cannot add or replace metrics.
            await _log(client, "weight", weight_kg=66.6, recorded_at="2024-06-30T23:00:00Z",
                       metrics={"bmi": 20}, expected=400)
            data = await _me(client)
            assert [(w["recorded_at"], w["weight_kg"]) for w in data["weights"]] == [
                ("2023-12-31T22:00:00+00:00", 71.2),
                ("2024-06-30T23:00:00+00:00", 70.1),
                ("2024-07-02T08:00:00+00:00", 69.5),
            ]
            assert not _points(data, "bmi")
    asyncio.run(run())


def test_historical_entries_do_not_override_current_linked_protein_target(db):
    async def run():
        async with _client(db) as client:
            db.protein_bw_link_set(personal.LOCAL, grams_per_kg=2)
            await _log(client, "weight", weight_kg=80, recorded_at="2024-08-01")
            await _log(client, "weight", weight_kg=75, recorded_at="2024-07-15")
            previous, current = (await _me(client))["weights"]
            assert db.protein_goal_get(0, personal.LOCAL)["daily_target_g"] == 160
            await _log(client, "weight", id=previous["id"], weight_kg=78)
            assert db.protein_goal_get(0, personal.LOCAL)["daily_target_g"] == 160
            await _log(client, "weight", id=current["id"], weight_kg=81)
            assert db.protein_goal_get(0, personal.LOCAL)["daily_target_g"] == 162
            await _log(client, "weight_delete", id=current["id"])
            assert db.protein_goal_get(0, personal.LOCAL)["daily_target_g"] == 156
            await _log(client, "weight_delete", id=previous["id"])
            assert db.protein_goal_get(0, personal.LOCAL) is None
            await _log(client, "weight", weight_kg=82)
            assert db.protein_goal_get(0, personal.LOCAL)["daily_target_g"] == 164
    asyncio.run(run())


def test_correct_and_delete_scale_rows_preserve_other_metrics_and_import_ledger(db):
    assert db.ha_mark_reading(OWNER, "measurement-id")
    # Some legacy databases have two weights at the same instant. Their
    # composition belongs to the timestamp, so it must survive the first delete.
    for uid, kg in ((OWNER, 76.3), (OWNER, 76.5), (OTHER, 93.2)):
        db.set_bodyweight(10, uid, kg, STAMP)
    db.add_body_metrics(10, OWNER, {"body_fat_pct": (21, "%")}, STAMP)
    db.add_body_metrics(10, OTHER, {"body_fat_pct": (30, "%")}, STAMP)

    async def run():
        async with _client(db) as client:
            assert (await client.post("/api/profile", json={"key": str(OWNER)})).status == 200
            first, second = (await _me(client))["weights"]
            await _log(client, "weight", id=first["id"], weight_kg=76.4)
            data = await _me(client)
            assert data["weights"][0] == {**first, "weight_kg": 76.4}
            assert _points(data, "body_fat_pct") == [[STAMP.isoformat(), 21]]
            await _log(client, "weight_delete", id=first["id"])
            assert _points(await _me(client), "body_fat_pct") == [[STAMP.isoformat(), 21]]
            await _log(client, "weight_delete", id=second["id"])
            await _log(client, "weight_delete", id=second["id"], expected=400)
            data = await _me(client)
            assert not data["weights"] and not _points(data, "body_fat_pct")
            assert db.latest_body_metrics(OTHER)["body_fat_pct"]["value"] == 30
            assert db.ha_reading_imported(OWNER, "measurement-id")
            assert not db.ha_mark_reading(OWNER, "measurement-id")
            assert db.add_body_metrics(10, OWNER, {"body_fat_pct": (22, "%")}, STAMP) == 0
            with db._conn() as conn:
                assert not conn.execute(
                    "SELECT 1 FROM body_metrics WHERE user_id = ?", (OWNER,),
                ).fetchone()
    asyncio.run(run())


@pytest.mark.parametrize("fields", [
    {"weight_kg": None}, {"weight_kg": "NaN"}, {"weight_kg": "inf"},
    {"weight_kg": True}, {"weight_kg": 0}, {"weight_kg": -1}, {"weight_kg": 126},
    {"recorded_at": "not a date"}, {"recorded_at": "9999-12-31T23:00:00Z"},
    {"recorded_at": "1800-05-02"}, {"recorded_at": "2024-10-06T02:30"},  # DST gap
    {"id": "not-an-id"}, {"id": "9" * 40},
    {"metrics": []}, {"metrics": {"unknown": 5}}, {"metrics": {"weight": 7}},
    {"metrics": {"body_fat_pct": 17, "body_water_pct": 101}},
    {"metrics": {"bmi": "NaN"}}, {"metrics": {"bone_mass_kg": True}},
    {"metrics": {"muscle_mass_kg": -5}},
])
def test_invalid_weight_or_composition_does_not_persist_partial_entries(db, fields):
    async def run():
        async with _client(db, options={"MAX_WEIGHT_KG": "125"}) as client:
            await _log(client, "weight", expected=400, **{"weight_kg": 75, **fields})
            data = await _me(client)
            assert data["weights"] == []
            assert all(not metric["points"] for metric in data["metrics"])
    asyncio.run(run())


def test_invalid_goals_and_non_json_requests_leave_goal_intact(db):
    async def run():
        async with _client(db) as client:
            await _log(client, "weight_goal", target_kg=72)
            for wrong in ({}, {"target_kg": 0}, {"target_kg": False}, {"target_kg": "NaN"},
                          {"target_kg": -1}, {"target_kg": 501}):
                await _log(client, "weight_goal", expected=400, **wrong)
            response = await client.post("/api/log", data={"action": "weight_goal"})
            assert response.status == 415
            assert (await client.post("/api/log", json=[])).status == 400
            assert (await _me(client))["goal"] == 72
    asyncio.run(run())
