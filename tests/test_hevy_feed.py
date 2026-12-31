"""Offline tests for Hevy feed delivery and selective Discord history recovery."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import discord
import pytest

from app import hevy_client, hevy_feed
from app.db import Database, _parse_iso

USER, GUILD, CHANNEL, BOT = 17, 22, 33, 44
START = datetime(2026, 3, 4, 10, tzinfo=UTC)
SENT = START + timedelta(days=2)
PROFILE = "https://hevy.com/user/tester"
WORKOUT = {
    "id": "one", "title": "Session", "start_time": START.isoformat(),
    "description": "private note", "exercises": [{"title": "Pull Up", "sets": [{"reps": 12}]}],
}


def link(db, uid=USER, guild=GUILD, name="Alex"):
    db.hevy_link(uid, guild, "test-key", name)
    with db._conn() as conn:
        conn.execute("UPDATE hevy_account SET linked_at=? WHERE user_id=?", (START.isoformat(), uid))


@pytest.fixture
def db():
    database = Database(":memory:")
    try:
        link(database)
        database.hevy_set_profile(USER, "Alex", PROFILE)
        yield database
    finally:
        database.close()


@pytest.fixture
def channel():
    return SimpleNamespace(id=CHANNEL, guild=SimpleNamespace(id=GUILD),
                           send=AsyncMock(), history=MagicMock())


@pytest.fixture
def worker(db, channel, monkeypatch):
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setenv("DISCORD_TOKEN", "test-token-not-used")
    from app import bot

    loop = SimpleNamespace(run_in_executor=AsyncMock(side_effect=lambda _, call: call()))
    monkeypatch.setattr(bot, "db", db)
    monkeypatch.setattr(bot, "bot", SimpleNamespace(
        user=SimpleNamespace(id=BOT), wait_until_ready=AsyncMock(),
        loop=loop, get_channel=Mock(return_value=channel),
    ))
    monkeypatch.setattr(bot, "HEVY_FEED_CHANNEL_ID", CHANNEL)
    monkeypatch.setattr(bot, "_hevy_enabled", lambda: True)
    for name, result in {
        "_integration_display_name": "Alex", "_hevy_templates": {}, "_hevy_routines": {},
        "_hevy_workout_total": 1, "_hevy_backfill_shapes": 0, "_hevy_deep_backfill": 0,
        "_hevy_drain_events": {"replaced": 0, "retracted": 0, "notices": []},
    }.items():
        monkeypatch.setattr(bot, name, AsyncMock(return_value=result))
    monkeypatch.setattr(hevy_client, "decrypt_key", Mock(return_value="test-only"))
    for name in ("fetch_workouts", "fetch_recent_workouts"):
        monkeypatch.setattr(hevy_client, name, Mock(return_value=[WORKOUT]))
    monkeypatch.setattr(hevy_client, "fetch_user_info", Mock(side_effect=AssertionError("network")))
    return bot


def imported(db, uid=USER, wid="one"):
    db.hevy_mark_workout(uid, wid)
    db.hevy_record_shape(uid, wid, None, "Session", START.isoformat(), None)


def message(embed, mid=101, author=BOT, at=SENT, webhook=None):
    return SimpleNamespace(id=mid, author=SimpleNamespace(id=author), webhook_id=webhook,
                           created_at=at, embeds=[embed], content="private message")


def receipts(db):
    with db._read_snapshot() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM hevy_feed_post ORDER BY id")]


def workout_embed(worker, name="Alex", profile=None):
    return worker._hevy_workout_embed(
        name, hevy_client.summarize_workout(WORKOUT), profile_url=profile, number=3,
    )


@pytest.mark.parametrize(("name", "profile"), [("Display name", None), ("Old name", PROFILE)])
def test_history_matches_exact_identity_and_start_but_saves_delivery_time(db, worker, channel, name, profile):
    imported(db)
    db.upsert_member(GUILD, USER, "tester", "Display name")
    post = message(workout_embed(worker, name, profile))
    channel.history.return_value.__aiter__.return_value = [post, post]
    assert asyncio.run(hevy_feed.recover_recent(db, channel, BOT)) == 1
    channel.history.assert_called_once_with(limit=100)
    assert asyncio.run(hevy_feed.recover_recent(db, channel, BOT)) == 0
    channel.send.assert_not_called()
    record, = receipts(db)
    assert (record["user_id"], record["workout_id"], record["kind"]) == (USER, "one", "workout")
    assert (record["guild_id"], record["channel_id"], record["message_id"]) == (GUILD, CHANNEL, post.id)
    assert record["status"] == "sent" and _parse_iso(record["at"]) == SENT
    assert "private" not in str(record) and PROFILE not in str(record)


def test_history_ignores_foreign_unlinked_retracted_prelink_and_lookalike_posts(db, worker, channel):
    imported(db)
    link(db, 18, GUILD + 1, "Foreign")
    link(db, 19, GUILD, "Removed")
    for uid in (18, 19, 20):
        imported(db, uid)
    db.hevy_retract_workout(19, "one")
    db.upsert_member(GUILD, 20, "unlinked", "Unlinked")
    good = workout_embed(worker)
    wrong_start = workout_embed(worker)
    wrong_start.timestamp = START + timedelta(seconds=1)
    wrong_footer = workout_embed(worker).set_footer(text="via Hevy clone")
    multiple = message(good)
    multiple.embeds.append(good)
    channel.history.return_value.__aiter__.return_value = [
        message(good, author=BOT + 1), message(good, webhook=19), multiple,
        message(good, at=START - timedelta(seconds=1)), message(wrong_start), message(wrong_footer),
        message(workout_embed(worker, profile=PROFILE + "-other")),
        *(message(workout_embed(worker, name)) for name in ("Foreign", "Removed", "Unlinked", "Alex B")),
    ]
    assert asyncio.run(hevy_feed.recover_recent(db, channel, BOT)) == 0
    assert not receipts(db)
    channel.send.assert_not_called()


@pytest.mark.parametrize("same_user", [False, True])
def test_history_never_guesses_between_workouts_at_the_same_time(db, worker, channel, same_user):
    imported(db)
    link(db, 18)
    imported(db, USER if same_user else 18, "two")
    channel.history.return_value.__aiter__.return_value = [message(workout_embed(worker))]
    assert asyncio.run(hevy_feed.recover_recent(db, channel, BOT)) == 0
    assert not receipts(db)


def test_worker_start_reads_one_channel_and_keeps_summaries_separate(db, worker, channel):
    history = discord.Embed(title="📚 Full Hevy history imported",
                            description="**Alex**'s complete Hevy history is in — 3 older workouts")
    history.set_footer(text="via Hevy · one-time history import")
    channel.history.return_value.__aiter__.return_value = [
        message(worker._hevy_backfill_embed("Alex", {"workouts": 3, "lifts": 2, "volume_kg": 50})),
        message(history, 102), message(worker._hevy_change_embed("Alex", "Test", "deleted", 1, 0, []), 103),
    ]
    asyncio.run(worker._hevy_poll_before())
    worker.bot.get_channel.assert_called_once_with(CHANNEL)
    assert [(r["kind"], r["workout_id"]) for r in receipts(db)] == [
        ("backfill", None), ("history", None), ("correction", None),
    ]
    channel.send.assert_not_called()


@pytest.mark.parametrize(("kind", "failed"), [("workout", False), ("workout", True), ("backfill", False)])
def test_sync_sends_once_and_stats_require_a_sent_individual_post(db, worker, channel, kind, failed):
    # This account is not the dashboard owner.
    if kind == "workout":
        db.hevy_mark_synced(USER)
        db.hevy_mark_backfilled(USER)
    if failed:
        channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "private")
    else:
        channel.send.return_value = SimpleNamespace(id=203, created_at=SENT)
    for expected in (1, 0):
        assert asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))["new"] == expected
    channel.send.assert_awaited_once()
    channel.history.assert_not_called()
    record, = receipts(db)
    assert record["kind"] == kind
    assert record["status"] == ("failed" if failed else "sent")
    assert record["message_id"] == (None if failed else 203)
    assert record["workout_id"] == ("one" if kind == "workout" else None)
    assert "private" not in str(record)
    with db._read_snapshot() as conn:
        rows = conn.execute("SELECT total_reps FROM hevy_workout_stats").fetchall()
    assert [r[0] for r in rows] == ([12] if kind == "workout" and not failed else [])


@pytest.mark.parametrize("code", ["auth", "unreadable", "fetch"])
def test_sync_errors_save_only_issue_code_then_clear_on_success(db, worker, channel, code):
    target = hevy_client.decrypt_key if code == "unreadable" else hevy_client.fetch_recent_workouts
    error = hevy_client.HevyAuthError if code == "auth" else hevy_client.HevyError
    target.side_effect = error("sensitive provider error")
    asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    with db._read_snapshot() as conn:
        row = conn.execute("SELECT * FROM hevy_sync_issue").fetchone()
        assert row["user_id"] == USER and row["code"] == code and "sensitive" not in str(dict(row))
    assert not receipts(db)
    target.side_effect = None
    hevy_client.fetch_recent_workouts.return_value = []
    asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    with db._read_snapshot() as conn:
        assert conn.execute("SELECT * FROM hevy_sync_issue").fetchone() is None
    channel.send.assert_not_called()


def test_local_recording_failure_does_not_resend_or_log_details(db, channel, monkeypatch, caplog):
    for method in ("hevy_record_post", "hevy_sync_issue"):
        monkeypatch.setattr(db, method, Mock(side_effect=RuntimeError("private failure")))
    embed = discord.Embed(title="private note")
    channel.send.return_value = SimpleNamespace(id=203, created_at=SENT)
    asyncio.run(hevy_feed.deliver(db, channel, USER, "correction", embed))
    hevy_feed.sync_issue(db, USER, "fetch")
    channel.send.assert_awaited_once_with(embed=embed)
    assert "private" not in caplog.text
