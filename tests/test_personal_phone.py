"""Exercise the real cookie and upload-key boundaries using a local test server."""
import asyncio
from zoneinfo import ZoneInfo

from aiohttp.test_utils import TestClient, TestServer

from app import personal, personal_phone, webui
from app.db import Database

SETTINGS = "/api/apple/phone"
UPLOAD = "/api/apple/ingest"
EXPORT = {
    "schema": "open-health-export/v1", "workouts": [{
        "type": "Walking", "id": "442c7248-9d5f-441e-be12-5319dcc97b5b",
        "start": "2025-01-01T00:00:00Z", "end": "2025-01-01T00:10:00Z",
        "durationMin": 10, "source": "Example Watch", "maxHr": 125,
        "route": [
            {"lat": 25.01, "lon": 14.01, "t": "2025-01-01T00:00:01Z", "alt": 20},
            {"lat": 25.02, "lon": 14.02, "t": "2025-01-01T00:10:00Z", "alt": 10},
        ],
    }], "metrics": [{"name": "step_count", "units": "count", "data": [
        {"id": "a6468dd2-246d-4e45-991a-6a79fd2c9a5b", "date": "2025-01-01T00:00:10Z",
         "qty": 1234, "source": "Example Watch"},
    ]}], "sleep": [], "deleted": [], "user_id": 999,
}
PROBE = {"schema": EXPORT["schema"], "workouts": [], "metrics": [],
         "deleted": [], "sleep": [], "test": True}


def _app(db):
    return webui.build_app(db=db, password="test", display_tz=ZoneInfo("Australia/Adelaide"))


async def _login(client):
    reply = await client.post("/login", data={"password": "test"}, allow_redirects=False)
    assert reply.status == 302


async def _key(client, action="create"):
    reply = await client.post(SETTINGS, json={"action": action})
    assert reply.status == 200
    assert reply.headers["Cache-Control"] == "no-store"
    auth = (await reply.json())["authorization"]
    assert auth.startswith("Bearer ")
    return {"Authorization": auth}


def test_phone_upload_is_write_only_idempotent_and_revocable(tmp_path):
    async def run():
        db = Database(tmp_path / "db.sqlite3")
        try:
            async with TestClient(TestServer(_app(db))) as client:
                assert (await client.post(SETTINGS, json={"action": "create"})).status == 401
                await _login(client)
                assert not (await (await client.get(SETTINGS)).json())["enabled"]
                assert (await client.post(UPLOAD, json=EXPORT)).status == 401
                header = await _key(client)
                assert (await client.post(SETTINGS, json={"action": "create"})).status == 400
                secret = header["Authorization"].split()[1]
                with db._conn() as c:
                    assert all(secret not in r[0] for r in c.execute("SELECT value FROM app_meta"))
                for path in (SETTINGS, "/api/me"):
                    assert secret not in await (await client.get(path)).text()

            # A fresh process, with no session, can upload but cannot read the journal.
            async with TestClient(TestServer(_app(db))) as client:
                assert (await client.post(UPLOAD, json=PROBE, headers=header)).status == 200
                assert not db.apple_health_count(personal.LOCAL)
                assert personal_phone.status(db, personal.LOCAL)["tested_at"]
                for path in ("/api/me", SETTINGS, "/api/health", "/api/health/day",
                             "/api/health/coverage", "/api/health/audit"):
                    assert (await client.get(path, headers=header)).status == 401
                for path in (SETTINGS, "/api/apple/import", "/api/log"):
                    assert (await client.post(path, headers=header, json=EXPORT)).status == 401
                assert (await client.post(UPLOAD, data=b"{}", headers=header)).status == 415
                assert (await client.post(UPLOAD, json={"schema": "incompatible"}, headers=header)).status == 400
                assert (await client.post(UPLOAD, json=PROBE, headers={"Authorization": "bad"})).status == 401
                for _ in range(2):
                    reply = await client.post(UPLOAD, headers=header, json=EXPORT)
                    assert reply.status == 200
                    assert await reply.json() == {"ok": True}
                assert db.apple_health_count(999) == 0
                assert db.apple_health_count(personal.LOCAL) == 1
                assert personal_phone.status(db, personal.LOCAL)["last_sync"]["repeated_samples"] == 1
                await _login(client)
                repeat = await (await client.post("/api/apple/import", json=EXPORT)).json()
                assert (repeat["duplicates"], repeat["repeated_samples"], repeat["routes"]) == (1, 1, 0)
                data = await (await client.get("/api/me")).json()
                assert data["apple"][0]["has_route"] and data["apple"][0]["max_heart_rate"] == 125
                assert "lat" not in data["apple"][0] and "route" not in data["apple"][0]
                url = "/api/apple/routes/" + data["apple"][0]["route_id"]
                reply = await client.get(url)
                assert reply.headers["Cache-Control"] == "no-store"
                track = await reply.json()
                assert track["route"][1]["alt"] == 10
                assert track["workout"]["max_heart_rate"] == 125
                assert track["heart_rate"]["samples"] == []
                assert track["satellite_provider"] == "eox"
                check = await (await client.get(url + "?check=1")).json()
                assert "heart_rate" not in check
                assert check["route"] == track["route"] and check["workout"] == track["workout"]
                assert (await client.get("/api/apple/routes/bad")).status == 404
                summary = await (await client.get("/api/health")).json()
                assert summary["samples"] == 1 and summary["days"][0]["steps"] == 1234
                coverage = await (await client.get("/api/health/coverage")).json()
                assert coverage["samples"] == coverage["routes"] == coverage["workout_ids"] == 1
                assert len(coverage["series"]) == 9
                reply = await client.get("/api/health/audit?user_id=999")
                assert reply.headers["Cache-Control"] == "no-store"
                report = await reply.json()
                assert report["samples"] == 1 and not report["duplicate_ids"]
                assert report["logs"] and "Example Watch" not in str(report)
                assert "442c7248" not in str(report) and "25.01" not in str(report)
                day = await (await client.get("/api/health/day?date=2025-01-01&page=1")).json()
                assert day["items"][0]["value"] == 1234
                assert (await client.get("/api/health/day?date=invalid")).status == 400
                updated = await _key(client, "rotate")
                assert (await client.post(UPLOAD, headers=header, json=EXPORT)).status == 401
                assert (await client.post(UPLOAD, headers=updated, json=PROBE)).status == 200
                assert (await client.post(SETTINGS, json={"action": "disconnect"})).status == 200
                assert (await client.post(UPLOAD, headers=updated, json=PROBE)).status == 401
                assert (await client.get(url)).status == 200
                await client.post("/logout")
                assert (await client.get(url, headers=updated)).status == 401
        finally:
            db.close()
    asyncio.run(run())


def test_phone_rejects_cross_profile_and_invalid_requests():
    async def run():
        db = Database(":memory:")
        try:
            db.meta_set(personal.OWNER, "42")
            async with TestClient(TestServer(_app(db))) as client:
                await _login(client)
                header = await _key(client)
                huge = dict(PROBE, padding="a" * 1100000)
                assert (await client.post(UPLOAD, headers=header, json=huge)).status == 200
                assert (await client.post(UPLOAD, headers=header, json=[])).status == 400
                reply = await client.post(UPLOAD, headers=header, json={**EXPORT, "workouts": [None]})
                assert reply.status == 200 and "warning" in await reply.json()
                assert personal_phone.status(db, 42)["last_sync"]["rejected"] == 1
                assert (await client.post(UPLOAD, headers=header, json=EXPORT)).status == 200
                assert personal_phone.status(db, 42)["skipped"] == 1
                me = await (await client.get("/api/me")).json()
                url = "/api/apple/routes/" + me["apple"][0]["route_id"]
                db.meta_set(personal.OWNER, "24")
                assert (await client.post(UPLOAD, headers=header, json=EXPORT)).status == 401
                assert (await client.get(url)).status == 404
                assert (await (await client.get("/api/health")).json())["days"] == []
                assert not (await (await client.get(SETTINGS)).json())["enabled"]
        finally:
            db.close()
    asyncio.run(run())


def test_tunnel_serves_only_the_authenticated_upload():
    async def run():
        db = Database(":memory:")
        app = _app(db)
        try:
            async with (TestClient(TestServer(app)) as journal,
                        TestClient(TestServer(app[webui.PHONE_RECEIVER])) as tunnel):
                await _login(journal)
                response = await journal.get("/training")
                policy = response.headers["Content-Security-Policy"]
                assert "img-src 'self' https://tile.openstreetmap.org" in policy
                assert "https://tiles.maps.eox.at" in policy and "api.mapbox.com" not in policy
                assert "default-src 'self'" in policy and "connect-src *" not in policy
                assert response.headers["Referrer-Policy"] == "no-referrer"
                for name in ("track.js", "street-map.js", "routes.js", "route-stats.js", "route-check.js",
                             "hevy.js", "hevy.css", "mapbox-logo.svg"):
                    assert (await journal.get("/static/" + name)).status == 200
                    assert (await tunnel.get("/static/" + name)).status == 404
                for bad in ("http://example.org", "https://a:b@host", "exam ple.org",
                            "example.org/admin", "example.org?token=guess", "//example.org"):
                    assert (await journal.post(SETTINGS, json={"action": "address", "address": bad})).status == 400
                addr = {"action": "address", "address": "https://Sync.Example.org/"}
                assert (await journal.post(SETTINGS, json=addr)).status == 200
                assert (await tunnel.post(UPLOAD, json=PROBE)).status == 401
                header = await _key(journal)
                assert (await (await journal.get(SETTINGS)).json())["url"] == "https://sync.example.org" + UPLOAD
                for path in ("/", "/login", "/setup", "/settings", "/healthz", "/static/app.js",
                             "/api/me", "/api/health", "/api/health/coverage", "/api/health/audit", SETTINGS,
                             "/api/apple/import", "/api/apple/routes/1"):
                    assert (await tunnel.get(path, headers=header)).status == 404
                    assert (await tunnel.post(path, headers=header, json=EXPORT)).status == 404
                assert (await tunnel.get(UPLOAD, headers=header)).status == 405
                assert (await tunnel.post(UPLOAD, headers=header, json=PROBE)).status == 200
                assert (await tunnel.post(UPLOAD, headers=header, json=EXPORT)).status == 200
                assert (await (await journal.get(SETTINGS)).json())["last_sync"]["samples"] == 1
                await journal.post(SETTINGS, json={"action": "disconnect"})
                assert (await tunnel.post(UPLOAD, headers=header, json=PROBE)).status == 401
        finally:
            db.close()
    asyncio.run(run())


def test_private_workout_status_counts_linked_summaries_and_tracks_by_owner(tmp_path):
    async def run():
        db = Database(tmp_path / "phone.sqlite3")
        try:
            async with TestClient(TestServer(_app(db))) as client:
                await _login(client)
                header = await _key(client)

                async def upload(body):
                    response = await client.post(UPLOAD, headers=header, json=body)
                    assert response.status == 200
                    # Upload-only clients never see journal counts, IDs or GPS.
                    assert (await response.json()).keys() <= {"ok", "warning", "test"}
                    reply = await client.get(SETTINGS)
                    assert reply.headers["Cache-Control"] == "no-store"
                    return await reply.json()

                state = await upload(PROBE)
                assert state["linked_workouts"] == state["saved_routes"] == 0
                assert state["last_workout_batch"] is None

                base = EXPORT["workouts"][0]
                other = {**base, "id": "12fbf0fe-d715-4e5f-9038-80a0ed01631a",
                         "start": "2025-01-02T00:00:00Z", "end": "2025-01-02T00:10:00Z"}
                del other["route"]
                empty = {**EXPORT, "workouts": [{**base, "route": []}, other]}
                state = await upload(empty)
                assert state["linked_workouts"] == 2 and state["saved_routes"] == 0
                batch = state["last_workout_batch"]
                assert (batch["workouts"], batch["with_routes"], batch["skipped_routes"]) == (2, 0, 0)

                # One genuine route, one malformed nonempty track, one absent.
                bad = {**other, "route": [{"lat": 999, "lon": 0, "t": other["start"]}]}
                state = await upload({**EXPORT, "workouts": [base, bad, other]})
                batch = state["last_workout_batch"]
                assert batch == {"at": state["last_sync"]["at"], "workouts": 3,
                                 "with_routes": 2, "saved_routes": 1, "skipped_routes": 1,
                                 "skipped_workouts": 0}
                assert state["linked_workouts"] == 2 and state["saved_routes"] == 1
                assert state["skipped_routes"] == state["skipped"] == 1

                # Metrics and connectivity checks leave workout feedback intact.
                for body in ({"schema": EXPORT["schema"], "metrics": EXPORT["metrics"]},
                             {**EXPORT, "workouts": []}, PROBE):
                    state = await upload(body)
                    assert state["last_workout_batch"] == batch
                    assert state["last_sync"]["repeated_samples"] == 1
                    assert state["skipped_routes"] == 1

                # Another HealthKit UUID can refer to an already-linked entry.
                with db._conn() as conn:
                    conn.execute("""
                        INSERT INTO apple_health_phone_id(user_id, healthkit_hash, workout_id)
                        SELECT user_id, 'other-phone-hash', workout_id
                        FROM apple_health_phone_id WHERE user_id=? LIMIT 1
                    """, (personal.LOCAL,))
                state = await upload(EXPORT)
                assert state["linked_workouts"] == 2 and state["saved_routes"] == 1
                replay = state["last_workout_batch"]
                assert (replay["with_routes"], replay["saved_routes"], replay["skipped_routes"]) == (1, 0, 0)
                assert (await (await client.get("/api/me")).json())["phone"] == state
                assert "other-phone-hash" not in str(state)
                assert base["id"] not in str(state) and "'lat':" not in str(state)
                db.meta_set(personal.OWNER, "999")
                other_state = await (await client.get(SETTINGS)).json()
                assert other_state["linked_workouts"] == other_state["saved_routes"] == 0
                assert other_state["last_workout_batch"] is None
        finally:
            db.close()
    asyncio.run(run())
