"""Local delivery receipts for the existing Hevy-only Discord feed."""

import logging
from collections import defaultdict
from datetime import datetime

import discord

from .db import _parse_iso

LOG = logging.getLogger("gymbot.hevy_feed")


def sync_issue(db, uid, code):
    try:
        db.hevy_sync_issue(uid, code)
    except Exception as exc:  # noqa: BLE001 - never disrupt polling over local diagnostics
        LOG.warning("Could not save Hevy sync status (%s).", type(exc).__name__)


async def deliver(db, channel, uid, kind, embed, workout_id=None) -> bool:
    """Never retry a successful send just because local bookkeeping failed."""
    try:
        message = await channel.send(embed=embed)
    except discord.HTTPException:
        LOG.info("Hevy feed delivery failed for %s", uid)
        message = None
    try:
        stamp = getattr(message, "created_at", None)
        db.hevy_record_post(
            uid, kind=kind, status="sent" if message is not None else "failed",
            guild_id=getattr(getattr(channel, "guild", None), "id", None),
            channel_id=getattr(channel, "id", None), workout_id=workout_id,
            message_id=getattr(message, "id", None),
            at=stamp if isinstance(stamp, datetime) else None,
        )
    except Exception as exc:  # noqa: BLE001 - do not replay a successful send
        LOG.warning("Could not save Hevy post status (%s).", type(exc).__name__)
    return message is not None


def _index(db, guild_id):
    """Restrict candidate identities and match keys to linked accounts in this guild."""
    accounts = {}
    by_time = defaultdict(list)
    with db._read_snapshot() as c:
        for r in c.execute("""
            SELECT a.user_id, a.linked_at, a.hevy_profile_url, a.hevy_username,
                   m.display_name, m.username, n.nickname
            FROM hevy_account a LEFT JOIN members m USING (guild_id, user_id)
            LEFT JOIN user_nicknames n USING (user_id) WHERE a.guild_id=?
        """, (guild_id,)):
            names = {r[k] for k in ("display_name", "username", "nickname", "hevy_username")}
            accounts[r["user_id"]] = (_parse_iso(r["linked_at"]), r["hevy_profile_url"],
                                      names - {None, "", "Member"})
        for uid, wid, started in c.execute("""
            SELECT h.user_id,h.workout_id,h.started_at FROM hevy_imported h
            JOIN hevy_account a USING (user_id) WHERE a.guild_id=? AND h.retracted_at IS NULL
        """, (guild_id,)):
            stamp = _parse_iso(started)
            if stamp:
                by_time[int(stamp.timestamp())].append((uid, wid))
    return accounts, by_time


def _match(embed, accounts, by_time, at):
    """Only recognise our own embed formats. Ignore ambiguous and pre-link matches."""
    footer = embed.footer.text or ""
    if footer != "via Hevy" and not footer.startswith("via Hevy · "):
        return None
    author, profile = embed.author.name, embed.author.url
    description = embed.description or ""
    if embed.title == "📥 Hevy history synced":
        kind = "backfill"
    elif embed.title == "📚 Full Hevy history imported":
        kind = "history"
    elif embed.title == "✏️ Hevy correction":
        kind = "correction"
    elif embed.timestamp and author and author.endswith(" finished a Hevy workout"):
        kind = "workout"
    else:
        return None
    matches = []
    candidates = (by_time.get(int(embed.timestamp.timestamp()), ()) if kind == "workout"
                  else [(uid, None) for uid in accounts])
    for uid, wid in candidates:
        linked, url, names = accounts[uid]
        if not linked or at < linked:
            continue
        if kind == "workout":
            # The embed timestamp is the workout start. The Discord message
            # creation time is the actual delivery time, often much later.
            if profile and url:
                found = profile == url
            else:
                found = any(author == f"🏋️ {name} finished a Hevy workout" for name in names)
        elif kind == "backfill":
            found = any(author == f"🏋️ {name}'s workouts imported" for name in names)
        elif kind == "history":
            found = any(description.startswith(f"**{name}**'s complete Hevy history is in") for name in names)
        else:
            found = any(description.startswith((name + " edited **", name + " deleted **")) for name in names)
        if found:
            matches.append((uid, wid, kind))
    return matches[0] if len(matches) == 1 else None


async def recover_recent(db, channel, bot_id):
    """One read-only page per worker start. No messages, notes or member text are copied."""
    if channel is None or not getattr(channel, "guild", None) or not bot_id:
        return 0
    guild = channel.guild.id
    accounts, by_time = _index(db, guild)
    if not accounts:
        return 0
    added = 0
    async for message in channel.history(limit=100):
        # Slash-command responses can use the identical workout embed. They
        # are not evidence that a workout was published by the feed worker.
        if (message.author.id != bot_id or message.webhook_id or len(message.embeds) != 1
                or getattr(message, "interaction_metadata", None)):
            continue
        match = _match(message.embeds[0], accounts, by_time, message.created_at)
        if match:
            uid, wid, kind = match
            added += db.hevy_record_post(
                uid, kind=kind, status="sent", guild_id=guild, channel_id=channel.id,
                message_id=message.id, workout_id=wid, at=message.created_at,
            )
    return added
