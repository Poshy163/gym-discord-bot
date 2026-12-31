"""Exercise the satellite proxy against a local stand-in. Never call Mapbox."""

import asyncio
from contextlib import asynccontextmanager, closing
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientError, web
from aiohttp.test_utils import TestClient, TestServer

from app import personal_maps, webui
from app.db import Database
from app.secretbox import SecretBox
from app.settings_service import SettingsService

TOKEN = "pk.fake-journal-map-token"
KEY = "STRAVA_MAPBOX_TOKEN"
BASE = "/api/maps/satellite/"
JPEG = b"\xff\xd8\xffsynthetic\xff\xd9"


async def _login(client):
    assert (await client.post("/login", data={"password": "test"}, allow_redirects=False)).status == 302


@asynccontextmanager
async def _journal(monkeypatch, handler, *, token=TOKEN, choose=False, login=True):
    upstream = web.Application()
    upstream.router.add_route("*", "/{path:.*}", handler)
    async with TestServer(upstream) as server:
        url = urlsplit(personal_maps._TILES)
        assert url.scheme == "https" and url.netloc == "api.mapbox.com"
        monkeypatch.setattr(personal_maps, "_TILES", str(server.make_url(url.path)))
        with closing(Database(":memory:")) as db:
            if choose:
                db.set_bodyweight(0, 1234, 70.5)
            env = {KEY: token, "STRAVA_MAP_STYLE": "outdoors-v12"} if token else {}
            settings = SettingsService(db, SecretBox.open_at(":memory:"), env)
            app = webui.build_app(db=db, password="test", settings=settings)
            async with TestClient(TestServer(app)) as client:
                if login:
                    await _login(client)
                yield client
            assert app[personal_maps._CLIENT].closed


def test_only_authenticated_owner_can_request_valid_tiles(monkeypatch):
    hits = []

    async def fake(request):
        hits.append(request.path)
        return web.Response(body=JPEG, content_type="image/jpeg")

    async def run():
        async with _journal(monkeypatch, fake, choose=True, login=False) as client:
            target = BASE + "0/0/0"
            assert (await client.get(target, headers={"Authorization": "Bearer ignored"})).status == 401
            await _login(client)
            assert (await client.get(target + "?user_id=1234")).status == 409
            assert (await client.post("/api/profile", json={"key": "1234"})).status == 200
            for bad in ("20/0/0", "-1/0/0", "1/2/0", "3/0/8", "19/524288/0", "2/1/1.png",
                        "2/-1/1", "0/0/00", "1/1.0/1", "10000000/0/1"):
                assert (await client.get(BASE + bad)).status == 400
            assert (await client.head(target)).status == 405
            assert (await client.get(target, headers={"Sec-Fetch-Site": "cross-site"})).status == 403
            assert not hits
            assert (await client.get(target)).status == 200
            assert len(hits) == 1
            await client.post("/logout")
            assert (await client.get(target)).status == 401

    asyncio.run(run())


def test_provider_follows_encrypted_setting_and_never_exposes_token(monkeypatch):
    seen = []

    async def fake(request):
        seen.append((request.path, dict(request.query), request.headers.copy()))
        return web.Response(body=JPEG, content_type="image/jpeg", headers={
            "Cache-Control": "public, max-age=43200, s-maxage=604800", "Age": "100",
            "X-Provider": TOKEN, "Set-Cookie": "unexpected=1",
        })

    async def run():
        async with _journal(monkeypatch, fake, token="") as client:
            when = "2025-01-01T00:00:00Z"
            workout = {"id": "442c7248-9d5f-441e-be12-5319dcc97b5b", "type": "Walking",
                       "start": when, "end": "2025-01-01T00:03:00Z", "durationMin": 3,
                       "route": [{"t": when, "lat": 1, "lon": 2}]}
            payload = {"schema": "open-health-export/v1", "workouts": [workout]}
            assert (await client.post("/api/apple/import", json=payload)).status == 200
            data = await (await client.get("/api/me")).json()
            route = "/api/apple/routes/" + data["apple"][0]["route_id"]
            target = BASE + "19/524287/123"
            assert (await (await client.get(route)).json())["satellite_provider"] == "eox"
            assert (await client.get(target)).status == 503
            assert not seen
            response = await client.post("/api/settings", json={"key": KEY, "value": TOKEN})
            assert response.status == 200 and TOKEN not in await response.text()
            settings = await (await client.get("/api/settings")).json()
            assert TOKEN not in str(settings)
            fields = {f["key"]: f for g in settings["groups"] for f in g["items"]}
            assert fields[KEY]["is_set"] and fields[KEY]["secret"] and not fields[KEY]["value"]
            assert "STRAVA_MAP_STYLE" not in fields
            assert settings["legacy_map_style"] == "outdoors-v12"
            result = await client.get(route)
            assert result.headers["Cache-Control"] == "no-store"
            body = await result.json()
            assert body["route"] and body["satellite_provider"] == "mapbox" and TOKEN not in str(body)
            assert not seen  # No automatic requests when the owner opens a route.
            tile = await client.get(target + "?access_token=ignored&url=ignored", headers={
                "Authorization": "Bearer local-only", "Referer": "https://example.invalid/private",
            })
            assert tile.status == 200 and await tile.read() == JPEG and tile.content_type == "image/jpeg"
            assert tile.headers["Cache-Control"] == "private, max-age=43100, must-revalidate"
            assert tile.headers["Vary"] == "Cookie" and "Set-Cookie" not in tile.headers
            assert TOKEN not in str(tile.headers)
            [(path, query, headers)] = seen
            assert path == "/styles/v1/mapbox/satellite-streets-v12/tiles/512/19/524287/123"
            assert query == {"access_token": TOKEN}
            assert not any(k in headers for k in ("Cookie", "Authorization", "Referer"))
            assert (await client.post("/api/settings", json={"key": KEY, "value": None})).status == 200
            assert (await client.get(target)).status == 503
            assert len(seen) == 1

    asyncio.run(run())


def test_upstream_errors_redirects_and_oversized_tiles_are_private(monkeypatch):
    hits = []
    monkeypatch.setattr(personal_maps, "_MAX_BYTES", 128)

    async def fake(request):
        index = len(hits)
        hits.append(request.path)
        if index == 0:
            raise web.HTTPFound(location="/other?token=" + TOKEN)
        if index == 1:
            return web.Response(status=429, text=TOKEN)
        if index == 2:
            return web.Response(text=TOKEN, content_type="image/svg+xml")
        if index == 3:
            return web.Response(body=b"invalid", content_type="image/jpeg")
        if index == 4:
            return web.Response(body=JPEG + TOKEN.encode(), content_type="image/jpeg")
        response = web.Response(body=JPEG * 20, content_type="image/jpeg")
        if index == 6:
            response.enable_chunked_encoding()
        return response

    async def run():
        async with _journal(monkeypatch, fake) as client:
            for i in range(7):
                response = await client.get(BASE + f"3/{i}/0", allow_redirects=False)
                assert response.status == 503 and response.headers["Cache-Control"] == "no-store"
                assert TOKEN not in await response.text() and TOKEN not in str(response.headers)
            assert len(hits) == 7 and all("/other" not in path for path in hits)

    asyncio.run(run())


@pytest.mark.parametrize("error", [ClientError, TimeoutError, ValueError])
def test_network_errors_never_echo_request_urls(monkeypatch, caplog, error):
    async def fake(_request):
        return web.Response(status=500)

    def failed(*args, **kwargs):
        raise error("https://example.invalid/?access_token=" + TOKEN)

    async def run():
        async with _journal(monkeypatch, fake) as client:
            monkeypatch.setattr(personal_maps.ClientSession, "get", failed)
            response = await client.get(BASE + "1/1/1")
            assert response.status == 503 and TOKEN not in await response.text()
            assert TOKEN not in caplog.text

    asyncio.run(run())


def test_private_pool_limits_parallel_requests_and_respects_no_store(monkeypatch):
    active = peak = 0

    async def fake(_request):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.02)
        active -= 1
        return web.Response(body=JPEG, content_type="image/jpeg",
                            headers={"Cache-Control": "max-age=3600, no-store"})

    async def run():
        async with _journal(monkeypatch, fake) as client:
            results = await asyncio.gather(*(client.get(BASE + f"4/{i}/0") for i in range(12)))
            assert 1 <= peak <= 6
            assert all(r.status == 200 and r.headers["Cache-Control"] == "no-store" for r in results)

    asyncio.run(run())
