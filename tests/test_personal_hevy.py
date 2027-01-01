"""Local Hevy dashboard tests. No Discord or Hevy client is required."""
import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import hevy_stats, webui
from app.db import Database
from app.personal_hevy import overview

OWNER = 961000000000000001
OTHER = 961000000000000002
GUILD = 961000000000000003
CHANNEL = 961000000000000004
MESSAGE = 961000000000000005
STAMP = datetime(2026, 3, 2, 12, tzinfo=UTC)


@pytest.fixture
def db():
    database = Database(":memory:")
    try:
        yield database
    finally:
        database.close()


def test_empty_and_upgrading_an_existing_installation(tmp_path):
    path = tmp_path / "journal.sqlite"
    db = Database(path)
    try:
        assert overview(db, -1) == {
            "accounts": [], "imports": [], "posts": [], "tracking": True,
            "scale_volume": False, "scale_volume_available": False,
        }
        db.hevy_link(OWNER, GUILD, "test")
        db.hevy_mark_workout(OWNER, "old")
        with db._conn() as conn:
            conn.execute("DROP TABLE hevy_feed_post")
            conn.execute("DROP TABLE hevy_sync_issue")
            conn.execute("DROP TABLE hevy_workout_stats")
        legacy = overview(db, -1)
        assert not legacy["tracking"] and not legacy["posts"]
        assert not legacy["accounts"][0]["owner"]
        assert legacy["accounts"][0]["name"] == f"Discord user {OWNER}"
        assert legacy["accounts"][0]["sync_issue"] is None
        assert legacy["imports"] == [{
            "user_id": str(OWNER), "title": "Imported workout", "started_at": None, "stats": None,
            "imported_at": legacy["accounts"][0]["last_imported_at"], "lifts_linked": None,
        }]
    finally:
        db.close()
    db = Database(path)
    try:
        assert overview(db, -1) == {**legacy, "tracking": True}
    finally:
        db.close()


def test_lists_only_linked_identities_without_loading_credentials_or_private_data(db):
    db.hevy_link(OWNER, GUILD, "secret-key")
    db.hevy_set_profile(OWNER, "alex", "https://example.com/secret-profile")
    db.upsert_member(GUILD, OWNER, "alex99", "Alex", avatar="secret-avatar")
    db.upsert_member(GUILD + 1, OWNER, "secret-user", "secret-name")
    db.upsert_member(GUILD, 123, "unknown", "secret-unlinked")
    db.hevy_link(OTHER, GUILD, "", "Casey")
    db.hevy_mark_synced(OWNER, STAMP)
    db.hevy_mark_workout(OWNER, "secret-id")
    db.hevy_record_shape(OWNER, "secret-id", "secret-routine", "Morning run",
                         "2026-03-01T09:00:00Z", None)
    db.hevy_record_import(OWNER, "secret-id", 0)
    db.hevy_mark_workout(123, "orphan")
    db.hevy_mark_workout(OWNER, "deleted")
    db.hevy_retract_workout(OWNER, "deleted")

    def restrict(action, table, column, *_):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION):
            return sqlite3.SQLITE_OK
        if action != sqlite3.SQLITE_READ:
            return sqlite3.SQLITE_DENY
        allowed = {
            # SQLite also reports an empty column when a join checks for row existence.
            "hevy_account": {"", "user_id", "guild_id", "hevy_username", "linked_at",
                             "last_synced_at", "api_key_enc"},
            "members": {"guild_id", "user_id", "username", "display_name"},
        }
        if table in allowed:
            return sqlite3.SQLITE_OK if column in allowed[table] else sqlite3.SQLITE_DENY
        if table in ("hevy_imported", "hevy_feed_post", "hevy_sync_issue", "sqlite_master",
                     "hevy_workout_stats", "app_meta"):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def no_credentials(cursor, row):
        # SQLite computes the nonempty-key flag, without returning the column.
        assert "secret-key" not in row
        assert "api_key_enc" not in {field[0] for field in cursor.description}
        return sqlite3.Row(cursor, row)

    db._connection.row_factory = no_credentials
    db._connection.set_authorizer(restrict)
    try:
        result = overview(db, OWNER)
    finally:
        db._connection.set_authorizer(None)
        db._connection.row_factory = sqlite3.Row
    assert "secret" not in json.dumps(result)
    owner, other = result["accounts"]
    assert owner["name"] == "Alex" and owner["hevy_username"] == "alex"
    assert owner["owner"] and owner["user_id"] == str(OWNER) and owner["key_saved"]
    assert owner["last_synced_at"] == STAMP.isoformat() and owner["workouts"] == 1
    assert other["name"] == "Casey" and not other["owner"] and other["workouts"] == 0
    assert not other["key_saved"]
    assert other["last_synced_at"] is None and other["last_imported_at"] is None
    assert result["imports"] == [{
        "user_id": str(OWNER), "title": "Morning run", "started_at": "2026-03-01T09:00:00+00:00",
        "imported_at": owner["last_imported_at"], "lifts_linked": 0, "stats": None,
    }]
    assert result["posts"] == []


def test_private_and_unpublished_workouts_do_not_expose_details(db):
    db.meta_set("personal_owner_v1", str(OWNER))
    for uid, title in ((OWNER, "My training"), (OTHER, "Private training")):
        db.hevy_link(uid, GUILD, "test")
        db.hevy_mark_workout(uid, "workout")
        db.hevy_record_shape(uid, "workout", None, title, "2026-03-01T08:00:00Z", None)
        db.hevy_record_import(uid, "workout", 4)
    assert hevy_stats.record(db, OWNER, "workout", {"set_count": 4})
    db.hevy_record_post(OWNER, kind="workout", status="sent", workout_id="workout")
    db.hevy_record_post(OTHER, kind="history", status="sent", workout_id="workout")
    db.hevy_record_post(OTHER, kind="workout", status="failed", workout_id="workout")
    result = overview(db, OWNER)
    assert "Private training" not in json.dumps(result)
    imports = {r["user_id"]: r for r in result["imports"]}
    assert imports[str(OWNER)]["stats"]["set_count"] == 4
    hidden = imports[str(OTHER)]
    assert hidden["title"] == "Imported workout"
    assert hidden["started_at"] is hidden["lifts_linked"] is hidden["stats"] is None

    db.hevy_record_post(OTHER, kind="workout", status="sent", workout_id="workout", at=STAMP)
    assert hevy_stats.record(db, OTHER, "workout", {"set_count": 7})
    result = overview(db, OWNER)
    published = next(r for r in result["imports"] if r["user_id"] == str(OTHER))
    assert published["title"] == "Private training" and published["stats"]["set_count"] == 7
    assert all("stats" not in p for p in result["posts"])
    db.hevy_record_shape(OTHER, "workout", None, "New unpublished title", None,
                         (STAMP + timedelta(days=1)).isoformat())
    result = overview(db, OWNER)
    assert "New unpublished title" not in json.dumps(result)
    assert next(r for r in result["imports"] if r["user_id"] == str(OTHER)) == hidden


def test_feed_preserves_destination_time_and_outcome_without_copying_messages(db):
    db.hevy_link(OWNER, GUILD, "key")
    db.hevy_link(OTHER, GUILD, "other")
    for uid, title in ((OWNER, "Push"), (OTHER, "Pull")):
        db.hevy_mark_workout(uid, "same-id")
        db.hevy_record_shape(uid, "same-id", None, title, None, None)
    sent = {"kind": "workout", "status": "sent", "guild_id": GUILD + 1, "channel_id": CHANNEL,
            "message_id": MESSAGE, "workout_id": "same-id", "at": STAMP}
    assert db.hevy_record_post(OWNER, **sent)
    assert not db.hevy_record_post(OWNER, **sent)
    assert not db.hevy_record_post(OTHER, **sent)
    assert db.hevy_record_post(OTHER, kind="backfill", status="sent", channel_id=CHANNEL,
                               message_id=MESSAGE + 1, at=STAMP - timedelta(days=1))
    for kind in ("history", "correction"):
        assert db.hevy_record_post(OWNER, kind=kind, status="failed", channel_id=CHANNEL,
                                   at=STAMP + timedelta(hours=1))
    correction, history, workout, backfill = overview(db, OWNER)["posts"]
    assert workout == {
        "user_id": str(OWNER), "kind": "workout", "status": "sent", "at": STAMP.isoformat(),
        "title": "Push", "channel_id": str(CHANNEL),
        "url": f"https://discord.com/channels/{GUILD + 1}/{CHANNEL}/{MESSAGE}",
    }
    assert backfill["url"] is None and backfill["user_id"] == str(OTHER)
    assert [correction["kind"], history["kind"]] == ["correction", "history"]
    assert all(p["status"] == "failed" and p["url"] is None for p in (correction, history))
    db.hevy_retract_workout(OWNER, "same-id")
    assert overview(db, OWNER)["posts"][2]["title"] is None


def test_no_error_text_or_unmatched_content_saved(db):
    db.hevy_link(OWNER, GUILD, "key")
    with pytest.raises(ValueError, match="Unknown Hevy"):
        db.hevy_sync_issue(OWNER, "private details")
    assert not db.hevy_record_post(OWNER, kind="unknown", status="sent")
    assert not db.hevy_record_post(OWNER, kind="workout", status="private details")
    assert db.hevy_record_post(OWNER, kind="workout", status="sent", workout_id="private details",
                               guild_id=GUILD, channel_id="private details", message_id=MESSAGE)
    with db._conn() as conn:
        assert tuple(conn.execute("SELECT workout_id, channel_id FROM hevy_feed_post").fetchone()) == (None, None)
    assert overview(db, OWNER)["posts"][0]["url"] is None


def test_sync_problem_recovery_relink_and_unlink(db):
    db.hevy_link(OWNER, GUILD, "key")
    for code in ("auth", "unreadable", "fetch", None):
        db.hevy_sync_issue(OWNER, code)
        assert overview(db, OWNER)["accounts"][0]["sync_issue"] == code
    db.hevy_sync_issue(OWNER, "fetch")
    db.hevy_mark_synced(OWNER)
    assert overview(db, OWNER)["accounts"][0]["sync_issue"] is None
    db.hevy_sync_issue(OWNER, "auth")
    db.hevy_link(OWNER, GUILD, "rotated")
    assert overview(db, OWNER)["accounts"][0]["sync_issue"] is None
    db.hevy_sync_issue(OWNER, "unreadable")
    db.hevy_mark_workout(OWNER, "workout")
    db.hevy_record_post(OWNER, kind="history", status="sent", message_id=MESSAGE)
    assert db.hevy_unlink(OWNER)
    assert not db.hevy_record_post(OWNER, kind="backfill", status="failed")
    db.hevy_sync_issue(OWNER, "auth")
    db.hevy_link(OWNER, GUILD, "new")
    result = overview(db, OWNER)
    assert result["accounts"][0]["sync_issue"] is None
    assert result["posts"] == result["imports"] == []
    assert db.hevy_record_post(OWNER, kind="history", status="sent", message_id=MESSAGE)


def test_caps_history_without_truncating_account_totals(db):
    db.hevy_link(OWNER, GUILD, "test")
    for i in range(55):
        db.hevy_mark_workout(OWNER, str(i))
        db.hevy_record_shape(OWNER, str(i), None, f"Session {i}", None, None)
        db.hevy_record_post(OWNER, kind="workout", status="sent", workout_id=str(i),
                            message_id=MESSAGE + i, at=STAMP + timedelta(minutes=i))
    result = overview(db, OWNER)
    assert result["accounts"][0]["workouts"] == 55
    for key in ("posts", "imports"):
        assert len(result[key]) == 50
        assert result[key][0]["title"] == "Session 54"
        assert result[key][-1]["title"] == "Session 5"


def test_scale_preference_only_accepts_the_authenticated_owners_hevy_link(db):
    db.meta_set("personal_owner_v1", str(OWNER))
    db.hevy_link(OTHER, GUILD, "other")
    path = "/api/hevy/scale-volume"

    async def run():
        app = webui.build_app(db=db, password="local-test")
        async with TestClient(TestServer(app)) as client:
            async def state():
                result = await (await client.get("/api/hevy/overview")).json()
                return result["scale_volume_available"], result["scale_volume"]

            assert (await client.post(path, json={"enabled": True})).status == 401
            await client.post("/login", data={"password": "local-test"}, allow_redirects=False)
            assert await state() == (False, False)
            assert (await client.post(path, json={"enabled": True})).status == 400
            db.hevy_link(OWNER, GUILD, "mine")
            assert await state() == (True, False)
            for bad in ({}, {"enabled": 1}, {"enabled": "false"}, {"enabled": True, "user_id": OTHER}):
                assert (await client.post(path, json=bad)).status == 400
            for enabled in (True, False, True):
                response = await client.post(path, json={"enabled": enabled})
                assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
                assert await response.json() == {"enabled": enabled}
                assert await state() == (True, enabled)
            db.hevy_unlink(OWNER)
            assert await state() == (False, False)
            db.hevy_link(OWNER, GUILD, "replacement")
            assert await state() == (True, False)
        async with TestClient(TestServer(app[webui.PHONE_RECEIVER])) as phone:
            assert (await phone.post(path, json={"enabled": True})).status == 404

    asyncio.run(run())


def test_dashboard_requires_session_and_owner_and_ignores_user_override(db):
    db.hevy_link(OTHER, GUILD, "secret-key")
    db.hevy_mark_workout(OTHER, "workout")
    db.hevy_record_shape(OTHER, "workout", None, "Private training", STAMP.isoformat(), None)
    path = f"/api/hevy/overview?user_id={OTHER}"

    async def run():
        app = webui.build_app(db=db, password="local-test")
        async with TestClient(TestServer(app)) as client:
            assert (await client.get(path)).status == 401
            login = await client.post("/login", data={"password": "local-test"}, allow_redirects=False)
            assert login.status == 302
            assert (await client.get(path)).status == 409
            assert (await client.post("/api/profile", json={"key": "-1"})).status == 200
            response = await client.get(path)
            assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
            data = await response.json()
            assert not data["accounts"][0]["owner"]
            assert data["imports"][0]["title"] == "Imported workout"
            assert "secret-key" not in json.dumps(data)
            assert (await client.post(path, json={})).status == 405
        async with TestClient(TestServer(app[webui.PHONE_RECEIVER])) as client:
            assert (await client.get(path)).status == 404

    asyncio.run(run())
