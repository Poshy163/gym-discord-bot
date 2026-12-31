"""The local dashboard and optional Hevy worker share only workout imports."""
import asyncio
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import TestClient, TestServer

from app import config, webui
from app.db import Database
from app.secretbox import SecretBox
from app.settings_service import SettingsService


def test_profile_overrides_other_switches_without_erasing_them():
    cfg = config.load(env={"INTEGRATIONS_ONLY": "true", "HA_DISABLED": "false",
                           "REMINDER_CHANNEL_ID": "123",
                           "ENABLE_MESSAGE_LOGGING": "true"})
    assert cfg["HA_DISABLED"] is False
    assert cfg["ENABLE_MESSAGE_LOGGING"] is False
    assert cfg["BODYWEIGHT_REMINDER_CHANNEL_ID"] == 123
    assert cfg["REMINDER_CHANNEL_ID"] is None
    assert cfg["WEEKLY_REPORT_CHANNEL_ID"] is None
    assert cfg.raw("REMINDER_CHANNEL_ID") == "123"
    assert cfg["HEVY_DISABLED"] is False
    assert cfg["STRAVA_DISABLED"] is False


@pytest.mark.parametrize("legacy_mode", ["true", "false"])
def test_personal_dashboard_preserves_history_and_shows_only_owners_imports(
    bridge, monkeypatch, tmp_path, legacy_mode,
):
    async def run():
        path = tmp_path / "gym.sqlite3"
        db = Database(path)
        settings = SettingsService(db, SecretBox.open_at(str(path)), {})
        db.settings_set("INTEGRATIONS_ONLY", legacy_mode)
        db.settings_set("HEVY_PUSH_BODYWEIGHT", "true")
        assert settings.current()["HEVY_PUSH_BODYWEIGHT"] is False
        db.set_guild_meta(1, "Test Gym", 1)
        db.upsert_member(1, 2, "member", "Test Member")
        db.hevy_link(2, 1, "private-hevy-token")
        db.hevy_link(3, 99, "other-guild-token")
        db.set_bodyweight(1, 2, 75.2)
        db.set_bodyweight(99, 3, 88.3)
        db.link_strava_account(2, 123, "private-access-token", "private-refresh-token",
                               123456, "activity:read", "Athlete")
        db.meta_set("preserved-history-marker", "untouched")
        app = webui.build_app(db=db, password="test", settings=settings)
        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/api/me")).status == 401
            await client.post("/login", data={"password": "test"})
            for route in ("/members/1", "/activity", "/api/messages/log?guild=1",
                          "/api/guilds", "/api/roles?guild=1", "/api/overview?guild=1"):
                assert (await client.get(route)).status == 404, route
            for route in ("/overview", "/weight", "/training", "/nutrition", "/settings"):
                assert (await client.get(route)).status == 200, route
            data = await (await client.get("/api/settings")).json()
            keys = {item["key"] for g in data["groups"] for item in g["items"]}
            assert {"HEVY_DISABLED", "STRAVA_DISABLED", "HA_DISABLED", "HA_BACKFILL_DAYS"} <= keys
            for retired in ("HEVY_PUSH_BODYWEIGHT", "BODYWEIGHT_REMINDER_CHANNEL_ID",
                            "REVO_DISABLED", "INTEGRATIONS_ONLY"):
                assert retired not in keys
                r = await client.post("/api/settings", json={"key": retired, "value": "1"})
                assert r.status == 400
            assert (await client.post("/api/profile", json={"key": "2"})).status == 200

            # Simulate the worker importing workouts through its own SQLite
            # connection, with the dashboard already live and the owner chosen.
            worker_db = Database(path, migrate=False)
            monkeypatch.setattr(bridge, "db", worker_db)
            try:
                for uid, guild_id, title in ((2, 1, "My workout"), (3, 99, "Other workout")):
                    bridge._hevy_import_workout(uid, guild_id, "Member", {
                        "id": f"w{uid}", "title": title,
                        "start_time": "2026-08-19T13:16:09+00:00",
                        "exercises": [{"title": "Bench Press (Barbell)",
                                       "sets": [{"weight_kg": 100, "reps": 5}]}],
                    })
            finally:
                worker_db.close()
            me = await (await client.get("/api/me?guild=99&user_id=3")).json()
            assert me["hevy"]["linked"] and me["strava"]["linked"]
            assert [w["title"] for w in me["hevy"]["workouts"]] == ["My workout"]
            assert len(me["lifts"]) == 1 and me["lifts"][0]["hevy"]
            assert [r["weight_kg"] for r in me["weights"]] == [75.2]
            assert "token" not in str(me)
            assert db.meta_get("preserved-history-marker") == "untouched"
            assert db.hevy_get(2)["api_key_enc"] == "private-hevy-token"
            assert db.hevy_get(3)["api_key_enc"] == "other-guild-token"
        db.close()
    asyncio.run(run())


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setenv("DISCORD_TOKEN", "test-token-not-used")
    from app import bot
    return bot


@pytest.mark.parametrize("old_profile", [False, True])
def test_discord_worker_has_no_message_or_tracking_handlers(bridge, monkeypatch, old_profile):
    import discord

    monkeypatch.setattr(bridge, "INTEGRATIONS_ONLY", old_profile)
    client = bridge.bot
    assert client.intents.value == discord.Intents(guilds=True).value
    for name in (
        "on_message", "on_message_edit", "on_raw_message_delete",
        "on_raw_bulk_message_delete", "on_raw_reaction_add",
        "on_voice_state_update", "on_presence_update", "on_member_join",
        "on_member_update", "on_audit_log_entry_create", "process_commands",
    ):
        assert not hasattr(client, name)
    assert {c.name for c in client.tree.get_commands()} == {"hevy"}


@pytest.mark.parametrize("command,subcommand", [
    ("ha_graph", None), ("bodyweight", None), ("bodyweight_goal", None),
    ("calories", None), ("strava_link", None), ("hevy", "mirror"),
])
def test_stale_commands_cannot_touch_the_database(bridge, monkeypatch, command, subcommand):
    database = MagicMock()
    monkeypatch.setattr(bridge, "db", database)
    options = [{"name": subcommand}] if subcommand else []
    interaction = SimpleNamespace(
        type=None, data={"name": command, "options": options}, response=AsyncMock(),
    )
    assert not asyncio.run(bridge._tree_interaction_check(interaction))
    interaction.response.send_message.assert_awaited_once()
    assert not database.mock_calls


def test_hevy_dm_link_works_without_member_mirroring(bridge, monkeypatch):
    guild = SimpleNamespace(id=987, fetch_member=AsyncMock())
    monkeypatch.setattr(bridge, "bot", SimpleNamespace(guilds=[guild]))
    monkeypatch.setattr(bridge, "HEVY_FEED_CHANNEL_ID", None)
    monkeypatch.setattr(bridge, "_effective_guild_for_dm", lambda _: None)
    monkeypatch.setattr(bridge.db, "message_is_blacklisted", lambda *_: False)
    interaction = SimpleNamespace(
        type=None, data={"name": "hevy", "options": [{"name": "link"}]},
        user=SimpleNamespace(id=9), extras={}, response=AsyncMock(), guild_id=None,
    )
    assert asyncio.run(bridge._tree_interaction_check(interaction))
    guild.fetch_member.assert_awaited_once_with(9)
    assert bridge._ctx_guild_id(interaction) == guild.id


def test_command_sync_removes_disabled_commands(bridge, monkeypatch):
    import discord
    from discord import app_commands

    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)

    async def callback(interaction):
        pass

    for name in ("hevy", "strava_status", "ha_status", "ha_graph", "bodyweight",
                 "bodyweight_goal", "calories", "protein", "coach"):
        tree.add_command(app_commands.Command(name=name, description=name, callback=callback))
    monkeypatch.setattr(bridge, "bot", SimpleNamespace(tree=tree))
    monkeypatch.setattr(bridge, "INTEGRATIONS_ONLY", False)
    monkeypatch.setattr(bridge, "DEV_GUILD", None)
    monkeypatch.setattr(bridge, "COMMAND_SCOPE", "global")
    monkeypatch.setattr(tree, "sync", AsyncMock(return_value=[]))
    monkeypatch.setattr(bridge, "db", MagicMock())
    asyncio.run(bridge._sync_commands(force=True))
    assert {c.name for c in tree.get_commands()} == {"hevy"}
    tree.sync.assert_awaited_once()


def test_guild_sync_withdraws_old_global_commands_and_tracks_app(bridge, monkeypatch):
    import discord
    from discord import app_commands

    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild = discord.Object(id=123)
    registrations = []

    async def callback(interaction):
        pass

    async def sync(*, guild=None):
        commands = tree.get_commands(guild=guild)
        registrations.append((guild, [c.name for c in commands]))
        return commands

    for name in ("hevy", "bodyweight"):
        tree.add_command(app_commands.Command(name=name, description=name, callback=callback))
    monkeypatch.setattr(bridge, "bot", SimpleNamespace(tree=tree, application_id=456))
    monkeypatch.setattr(bridge, "DEV_GUILD", guild)
    monkeypatch.setattr(bridge, "COMMAND_SCOPE", "guild")
    monkeypatch.setattr(tree, "sync", sync)
    metadata = {}
    monkeypatch.setattr(bridge, "db", SimpleNamespace(meta_get=metadata.get, meta_set=metadata.__setitem__))
    assert asyncio.run(bridge._sync_commands())["action"] == "guild"
    assert registrations == [(guild, ["hevy"]), (None, [])]
    assert asyncio.run(bridge._sync_commands())["action"] == "skipped"
    bridge.bot.application_id = 789
    assert asyncio.run(bridge._sync_commands())["action"] == "guild"
    assert registrations == [(guild, ["hevy"]), (None, [])] * 2


def test_legacy_config_cannot_restart_non_hevy_jobs(bridge, monkeypatch):
    # Start from a previously unrestricted operator installation.
    monkeypatch.setattr(bridge, "INTEGRATIONS_ONLY", False)
    for name in (
        "ENABLE_MEMBER_MIRROR", "ENABLE_MESSAGE_LOGGING", "BACKFILL_ON_START",
        "ENABLE_VOICE_TRACKING", "ENABLE_PRESENCE_TRACKING",
        "BODYWEIGHT_REMINDER_CHANNEL_ID", "REMINDER_CHANNEL_ID",
        "DAILY_UPDATE_CHANNEL_ID", "WEEKLY_REPORT_CHANNEL_ID",
    ):
        monkeypatch.setattr(bridge, name, 123)
    monkeypatch.setattr(bridge, "_hevy_enabled", lambda: True)
    monkeypatch.setattr(bridge, "_ha_enabled", lambda: True)
    monkeypatch.setattr(bridge, "_strava_enabled", lambda: True)
    monkeypatch.setattr(bridge, "_start_strava_server", AsyncMock())
    monkeypatch.setattr(bridge, "_sync_commands", AsyncMock())
    monkeypatch.setattr(bridge, "_start_ready_task", MagicMock())
    monkeypatch.setattr(bridge, "db", MagicMock())
    monkeypatch.delenv(bridge.workerlink.ROLE_ENV, raising=False)
    loops = {}
    for name in (
        "hevy_poll", "online_heartbeat", "weekly_reminder", "bodyweight_reminder",
        "streak_saver_loop", "daily_update", "weekly_report", "revo_attendance_poll",
        "strava_recovery_poll", "ha_poll",
    ):
        loops[name] = MagicMock()
        loops[name].is_running.return_value = False
        monkeypatch.setattr(bridge, name, loops[name])

    asyncio.run(bridge.setup_hook())
    asyncio.run(bridge.on_ready())
    bridge._start_strava_server.assert_not_awaited()
    bridge._sync_commands.assert_awaited_once()
    bridge._start_ready_task.assert_not_called()
    assert [k for k, loop in loops.items() if loop.start.called] == ["hevy_poll"]
    bridge._register_rpc_methods()
    assert set(bridge.RPC_METHODS) == {"status", "reload_config"}
