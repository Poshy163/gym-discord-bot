"""Offline tests for Hevy feed delivery and selective Discord history recovery."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import discord
import pytest

from app import hevy_client, hevy_feed, hevy_volume, personal_hevy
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


def scale_session(db, worker):
    db.meta_set("personal_owner_v1", str(USER))
    db.set_bodyweight(0, USER, 80.3, recorded_at=START - timedelta(days=1), home_assistant=True)
    db.set_bodyweight(0, USER, 81.8, recorded_at=START - timedelta(minutes=9))
    db.set_bodyweight(0, USER, 79.2, recorded_at=START + timedelta(minutes=15), home_assistant=True)
    db.set_bodyweight(0, 18, 91.1, recorded_at=START - timedelta(seconds=1), home_assistant=True)
    workout = dict(WORKOUT, exercises=[
        {"title": "Pull Up (Assisted)", "exercise_template_id": "A",
         "sets": [{"weight_kg": 30, "reps": 6}] * 2},
        {"title": "Press", "exercise_template_id": "P", "sets": [{"weight_kg": 40, "reps": 5}]},
    ])
    worker._hevy_templates.return_value = {
        "A": {"type": "bodyweight_assisted", "primary_muscle_group": "lats"},
        "P": {"type": "weight_reps", "primary_muscle_group": "chest"},
    }
    hevy_client.fetch_workouts.return_value = [workout]
    hevy_client.fetch_recent_workouts.return_value = [workout]
    return workout


@pytest.mark.parametrize("backfill", [True, False])
def test_scale_is_used_only_for_the_total_on_new_cards_and_personal_pages(db, worker, channel, backfill):
    scale_session(db, worker)
    hevy_volume.configure(db, USER, True)
    if not backfill:
        db.hevy_mark_synced(USER)
        db.hevy_mark_backfilled(USER)
    channel.send.return_value = SimpleNamespace(id=203, created_at=SENT)
    result = asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    assert result["volume_kg"] == 803.6 and result["estimated"]
    card = channel.send.await_args.kwargs["embed"]
    assert "**803.6 kg** estimated volume" in card.description
    for private in ("80.3", "81.8", "79.2", "91.1", "603.6", "Muscle split", "Home Assistant"):
        assert private not in str(card.to_dict())
    with db._read_snapshot() as conn:
        key = personal_hevy.history(conn, USER)[0]["detail_key"]
        stats = conn.execute("SELECT volume_kg, volume_partial FROM hevy_workout_stats").fetchone()
        assert tuple(stats) == (200, 1)
        payload = conn.execute("SELECT payload FROM hevy_workout_details").fetchone()[0]
        assert "80.3" not in payload and "803.6" not in payload

    def check(kg, source):
        overview = personal_hevy.overview(db, USER)
        full = personal_hevy.workout(db, USER, key)
        for info in [overview["imports"][0]["stats"], full]:
            assert info["volume_kg"] == kg and info["volume_source"] == source
        return full

    detail = check(803.6, "scale")
    confirmed = personal_hevy.set_volume(db, USER, key, detail["volume_version"], 799)
    assert check(799, "manual")["scale_estimate_kg"] == 803.6
    hevy_volume.configure(db, USER, False)
    assert "scale_estimate_kg" not in check(799, "manual")
    personal_hevy.set_volume(db, USER, key, confirmed["volume_version"], None)
    check(200, "partial")
    hevy_volume.configure(db, USER, True)
    db.set_bodyweight(0, USER, 83, recorded_at=START - timedelta(hours=2), home_assistant=True)
    check(836, "scale")
    assert asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))["new"] == 0
    channel.send.assert_awaited_once()


def test_scale_supported_zero_volume_stays_visible_on_the_card(db, worker):
    workout = scale_session(db, worker)
    hevy_volume.configure(db, USER, True)
    workout["exercises"] = [{"title": "Pull Up (Assisted)", "sets": [{"weight_kg": 90, "reps": 4}]}]
    base = hevy_client.summarize_workout(workout)
    summary = hevy_volume.for_feed(db, db.hevy_get(USER), workout, base, None)
    assert "**0 kg** estimated volume" in worker._hevy_workout_embed("Alex", summary).description


def test_scale_permission_cannot_carry_over_or_override_a_note(db, worker, monkeypatch):
    workout = scale_session(db, worker)
    row = db.hevy_get(USER)
    link(db, 18)
    other = db.hevy_get(18)
    with pytest.raises(ValueError):
        hevy_volume.configure(db, 18, True)
    forbidden = Mock(side_effect=AssertionError("unexpected scale lookup"))
    monkeypatch.setattr("app.db.hevy_scale_weight", forbidden)

    def show(account, session):
        base = hevy_client.summarize_workout(session)
        return hevy_volume.for_feed(db, account, session, base, None)["volume_source"]

    assert show(row, workout) == "partial"
    hevy_volume.configure(db, USER, True)
    assert show(other, workout) == "partial"
    assert show(row, dict(workout, description="Hevy volume: 900 kg")) == "note"
    assert show(row, dict(workout, start_time=None, created_at=START.isoformat())) == "partial"
    db.hevy_link(USER, GUILD, "new-key")
    assert show(db.hevy_get(USER), workout) == "partial"
    hevy_volume.configure(db, USER, True)
    assert show(row, workout) == "partial"
    forbidden.assert_not_called()


def test_scale_setting_is_rechecked_after_waiting_for_discord_details(db, worker, channel):
    scale_session(db, worker)
    db.hevy_mark_synced(USER)
    db.hevy_mark_backfilled(USER)
    hevy_volume.configure(db, USER, True)
    worker._hevy_workout_total.side_effect = lambda *_: hevy_volume.configure(db, USER, False)
    asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    assert "**200 kg** external load only" in channel.send.await_args.kwargs["embed"].description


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


def interaction(channel, uid=USER):
    return SimpleNamespace(
        channel=channel, channel_id=channel.id, guild_id=GUILD,
        user=SimpleNamespace(id=uid, display_name="Alex"),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


@pytest.mark.parametrize("replace", [True, False])
def test_link_changed_while_workouts_in_flight(db, worker, channel, replace):
    def fetch(*args, **kwargs):
        db.hevy_unlink(USER)
        if replace:
            db.hevy_link(USER, GUILD, "new-key")
        return [WORKOUT]

    hevy_client.fetch_recent_workouts.side_effect = fetch
    result = asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    assert result["error"] == "link_changed"
    assert not db.hevy_workout_imported(USER, "one") and not receipts(db)
    channel.send.assert_not_called()
    if replace:
        assert db.hevy_get(USER)["last_synced_at"] is None


def test_feed_disabled_while_post_details_are_loading(db, worker, channel, monkeypatch):
    db.hevy_mark_synced(USER)
    db.hevy_mark_backfilled(USER)

    async def disable_feed(*_):
        monkeypatch.setattr(worker, "HEVY_FEED_CHANNEL_ID", None)
        return {}

    monkeypatch.setattr(worker, "_hevy_routines", disable_feed)
    result = asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    assert result["new"] == 1 and not receipts(db)
    channel.send.assert_not_called()


def test_manual_sync_reports_unreadable_key_and_failed_post(worker, channel):
    ctx = interaction(channel)
    hevy_client.decrypt_key.side_effect = hevy_client.HevyUnavailable("private")
    asyncio.run(worker.hevy_sync_cmd.callback(ctx))
    reply = ctx.followup.send.await_args.args[0]
    assert "/hevy link" in reply and "private" not in reply
    assert ctx.response.defer.await_args.kwargs["ephemeral"]
    hevy_client.decrypt_key.side_effect = None
    channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "private")
    asyncio.run(worker.hevy_sync_cmd.callback(ctx))
    reply = ctx.followup.send.await_args.args[0]
    assert "could not be posted" in reply and "private" not in reply


def test_failed_lift_insert_rolls_back_claim_and_retries_without_duplicates(db, worker, channel):
    workout = dict(WORKOUT, exercises=[{
        "title": "Bench Press", "sets": [{"weight_kg": 60}, {"weight_kg": 80}],
    }])
    hevy_client.fetch_recent_workouts.return_value = [workout]
    db.audit_live = True
    with db._conn() as conn:
        conn.execute("""
            CREATE TRIGGER simulate_failure BEFORE INSERT ON lifts WHEN new.weight_kg = 80
            BEGIN SELECT RAISE(ABORT, 'synthetic storage failure'); END
        """)
    result = asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))
    assert result["error"] == "storage" and result["new"] == 0
    assert db.hevy_get(USER)["last_synced_at"] is None
    assert not db.hevy_workout_imported(USER, "one") and not db.hevy_lift_provenance(USER, "one")[2]
    channel.send.assert_not_called()
    with db._conn() as conn:
        conn.execute("DROP TRIGGER simulate_failure")
    assert asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))["new"] == 1
    assert db.hevy_lift_provenance(USER, "one")[2] == 2
    db.hevy_unlink(USER)
    link(db)
    db.hevy_set_profile(USER, "Alex", PROFILE)
    assert asyncio.run(worker._hevy_sync_account(db.hevy_get(USER)))["new"] == 0
    assert db.hevy_lift_provenance(USER, "one")[2] == db.hevy_get_import(USER, "one")["lifts_linked"] == 2
    channel.send.assert_awaited_once()


@pytest.mark.parametrize("in_feed", [True, False])
def test_self_recent_scale_estimates_only_in_the_configured_feed_or_dm(db, worker, channel, in_feed):
    scale_session(db, worker)
    hevy_volume.configure(db, USER, True)
    ctx = interaction(channel)
    if not in_feed:
        ctx.channel_id += 1
    asyncio.run(worker.hevy_recent_cmd.callback(ctx))
    text = ctx.followup.send.await_args.kwargs["embed"].description
    assert ("**803.6 kg** estimated volume" if in_feed else "**200 kg** external load only") in text
    assert "80.3" not in text


def test_member_recent_uses_only_original_card_in_its_own_feed(db, worker, channel):
    target = SimpleNamespace(id=USER, display_name="Alex")
    imported(db)
    ctx = interaction(channel, USER + 1)
    channel.fetch_message = AsyncMock(return_value=message(workout_embed(worker)))
    recent = worker.hevy_recent_cmd.callback
    asyncio.run(recent(ctx, target))
    channel.fetch_message.assert_not_called()
    db.hevy_record_post(USER, kind="workout", status="sent", workout_id="one",
                        channel_id=CHANNEL, message_id=101)
    ctx.channel_id = CHANNEL + 1
    asyncio.run(recent(ctx, target))
    channel.fetch_message.assert_not_called()
    ctx.channel_id = CHANNEL
    asyncio.run(recent(ctx, target))
    hevy_client.decrypt_key.assert_not_called()
    hevy_client.fetch_workouts.assert_not_called()
    channel.fetch_message.assert_awaited_once_with(101)
    assert ctx.followup.send.await_args.kwargs["embed"] is channel.fetch_message.return_value.embeds[0]
    db.hevy_retract_workout(USER, "one")
    asyncio.run(recent(ctx, target))
    channel.fetch_message.assert_awaited_once()
    # The user can still explicitly request their own latest workout.
    own = interaction(channel)
    asyncio.run(recent(own))
    hevy_client.fetch_workouts.assert_called_once()
    assert own.followup.send.await_args.kwargs["embed"].title == "Session"


def test_routines_exclude_deleted_and_private_titles_when_viewed_by_others(db, worker, channel):
    for i, title in enumerate(("Public", "Private", "Removed")):
        db.hevy_mark_workout(USER, str(i))
        db.hevy_record_shape(USER, str(i), "r", title, (START + timedelta(hours=i)).isoformat(), None)
    for i in (0, 2):
        db.hevy_record_post(USER, kind="workout", status="sent", workout_id=str(i),
                            channel_id=CHANNEL, message_id=101 + i)
    db.hevy_retract_workout(USER, "2")
    assert db.hevy_imported_count(USER) == 2
    own, = db.hevy_routine_usage(USER)
    assert own["sessions"] == 2 and own["last_title"] == "Private"
    ctx = interaction(channel, USER + 1)
    asyncio.run(worker.hevy_routines_cmd.callback(ctx, SimpleNamespace(id=USER, display_name="Alex")))
    card = ctx.response.send_message.await_args.kwargs["embed"]
    assert "Public" in card.description and "1 session" in card.description
    assert "Private" not in card.description and "Removed" not in card.description
