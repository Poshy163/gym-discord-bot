"""Serve satellite tiles without sending route data or browser headers to Mapbox."""

import re

from aiohttp import (
    ClientError,
    ClientSession,
    ClientTimeout,
    DummyCookieJar,
    TCPConnector,
    web,
)

_CLIENT = web.AppKey("satellite_client", ClientSession)
_TILES = "https://api.mapbox.com/styles/v1/mapbox/satellite-streets-v12/tiles/512"
_MAX_BYTES = 2 * 1024 * 1024
_SIGNATURES = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n"}


def _token(settings):
    cfg = settings.current() if settings is not None else {}
    return (cfg["STRAVA_MAPBOX_TOKEN"] or "").strip() if "STRAVA_MAPBOX_TOKEN" in cfg else ""


def provider(settings):
    return "mapbox" if _token(settings) else "eox"


async def open_tiles(app):
    # A shared pool bounds simultaneous requests. The total timeout also
    # includes time queued for a connection.
    async with ClientSession(
        connector=TCPConnector(limit=6), timeout=ClientTimeout(total=10, connect=6, sock_read=5),
        cookie_jar=DummyCookieJar(), auto_decompress=False, headers={"Accept-Encoding": "identity"},
    ) as client:
        app[_CLIENT] = client
        yield


def _cache(headers):
    # Only allow private freshness for the remaining browser max-age. Never
    # forward arbitrary provider headers, URLs or the shared CDN lifetime.
    policy = ",".join(headers.getall("Cache-Control", [])).lower()
    ages = re.findall(r'(?:^|,)\s*max-age\s*=\s*"?([0-9]{1,10})"?\s*(?=,|$)', policy)
    age = headers.get("Age", "0")
    if ("no-store" in policy or "no-cache" in policy or len(ages) != 1
            or not re.fullmatch("[0-9]{1,10}", age)):
        return "no-store"
    seconds = max(0, min(43200, int(ages[0]) - int(age)))
    return f"private, max-age={seconds}, must-revalidate"


async def satellite(request, settings):
    if request.headers.get("Sec-Fetch-Site") in ("same-site", "cross-site"):
        raise web.HTTPForbidden()
    parts = [request.match_info[k] for k in ("z", "x", "y")]
    if not all(re.fullmatch(r"0|[1-9][0-9]{0,5}", s) for s in parts):
        raise web.HTTPBadRequest(text="Invalid tile coordinates.")
    z, x, y = map(int, parts)
    if z > 19 or max(x, y) >= 1 << z:
        raise web.HTTPBadRequest(text="Invalid tile coordinates.")

    unavailable = web.Response(status=503, text="Satellite tile unavailable.")
    token = _token(settings)
    if not token:
        return unavailable
    try:
        async with request.app[_CLIENT].get(
            f"{_TILES}/{z}/{x}/{y}", params={"access_token": token}, allow_redirects=False,
        ) as resp:
            signature = _SIGNATURES.get(resp.content_type)
            if (resp.status != 200 or not signature or (resp.content_length or 0) > _MAX_BYTES
                    or resp.headers.get("Content-Encoding", "identity") != "identity"):
                return unavailable
            body = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                if len(body) + len(chunk) > _MAX_BYTES:
                    return unavailable
                body.extend(chunk)
            if not body.startswith(signature) or token.encode() in body:
                return unavailable
            return web.Response(body=body, content_type=resp.content_type, headers={
                "Cache-Control": _cache(resp.headers), "Vary": "Cookie",
                "Cross-Origin-Resource-Policy": "same-origin",
            })
    except (ClientError, OSError, ValueError):
        # HTTP errors may contain the complete URL including the token.
        return unavailable
