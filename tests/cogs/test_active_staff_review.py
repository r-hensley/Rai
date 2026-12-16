import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs.ai import AI
from cogs.interactions import Interactions
from cogs.utils.active_staff import (
    ACTIVE_STAFF_ROLE_ID, JP_GUILD_ID, RESOLVED_STAFF_PING_TITLE, STAFF_ALERT_CHANNEL_ID,
    STAFF_REVIEW_ROLE_ID, hf,
)
from tests.discord_fakes import (
    discord_not_found, make_bot, make_channel, make_context, make_guild, make_interaction,
    make_member, make_message, make_message_reference, make_role,
)


@pytest.fixture
def incident(monkeypatch):
    now = datetime(2026, 7, 9, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(discord.utils, "utcnow", lambda: now)
    guild = make_guild(guild_id=JP_GUILD_ID, owner_id=2, ban=AsyncMock())
    staff = make_role(role_id=ACTIVE_STAFF_ROLE_ID, guild=guild)
    reviewer = make_role(role_id=STAFF_REVIEW_ROLE_ID, guild=guild)
    guild.me = make_member(member_id=3, guild=guild, bot=True, top_role=10,
                           guild_permissions=SimpleNamespace(ban_members=True))
    source = make_channel(guild=guild)
    staff_channel = make_channel(channel_id=STAFF_ALERT_CHANNEL_ID, guild=guild)
    unrelated_channel = make_channel(channel_id=4, guild=guild, send=AsyncMock())
    target = make_member(
        member_id=5, guild=guild, top_role=1, joined_at=now - timedelta(days=70),
        created_at=now - timedelta(days=480), display_avatar=SimpleNamespace(url="https://example.com/avatar.png"),
    )
    moderator = make_member(member_id=6, guild=guild, roles=[reviewer], top_role=7)
    reporter = make_member(member_id=7, guild=guild)
    original = make_message(message_id=8, author=target, channel=source, content="Reported text", webhook_id=None)
    card = make_message(message_id=9, channel=source, author=guild.me, edit=AsyncMock())
    alert = make_message(message_id=10, channel=staff_channel, author=guild.me, edit=AsyncMock())

    async def send_staff_alert(content, *, embeds, **kwargs):
        alert.embeds = embeds
        return alert

    staff_channel.send = AsyncMock(side_effect=send_staff_alert)
    staff_channel.fetch_message = AsyncMock(return_value=alert)
    ping = make_message(
        message_id=11, author=reporter, channel=source, created_at=now,
        content=f"<@&{staff.id}> {moderator.mention}", role_mentions=[staff], type=discord.MessageType.reply,
        reference=make_message_reference(resolved=original), reply=AsyncMock(return_value=card),
    )
    ctx = make_context(message=ping)
    daily_stats = {
        (now - timedelta(days=offset)).strftime('%Y%m%d'): {
            str(target.id): {'channels': {str(source.id): amount}},
            str(reporter.id): {'channels': {str(source.id): 800}},
        }
        for offset, amount in [(0, 4), (29, 17), (30, 100)]
    }
    bot = make_bot(
        user=guild.me, get_context=AsyncMock(return_value=ctx),
        db={"modlog": {}, "ai_features": {"enabled": False},
            "staff_ping": {str(guild.id): {"channel": unrelated_channel.id}}},
        stats={str(guild.id): {'enable': True, 'messages': daily_stats}},
    )
    monkeypatch.setattr(hf.here, "bot", bot)
    monkeypatch.setattr("cogs.ai.utils.get_traceback_logging_channel_id", lambda: 0)
    interactions = Interactions.__new__(Interactions)
    interactions.bot = bot
    bot.get_cog = Mock(return_value=interactions)
    ai = AI.__new__(AI)
    ai.bot = bot
    return SimpleNamespace(ai=ai, alert=alert, bot=bot, card=card, guild=guild, moderator=moderator,
                           original=original, ping=ping, staff_channel=staff_channel, target=target,
                           unrelated_channel=unrelated_channel)


async def open_review(incident):
    await incident.ai.on_message(incident.ping)
    incident.ping.reply.assert_awaited_once()
    return incident.ping.reply.await_args.kwargs["view"]


@pytest.mark.asyncio
@pytest.mark.parametrize("can_read_history", [True, False])
async def test_ban_uses_reply_author_and_resolves_exact_staff_alert(incident, can_read_history):
    view = await open_review(incident)
    assert incident.ping.reply.await_args.kwargs["allowed_mentions"].to_dict() == {"parse": []}
    assert incident.target.mention in view.embed.description
    assert incident.original.jump_url in view.embed.description
    assert str(STAFF_ALERT_CHANNEL_ID) not in view.embed.description
    assert incident.ping.jump_url in incident.alert.embeds[0].description
    assert {field.name: field.value for field in view.embed.fields} == {
        "Joined server": f"<t:{int(incident.target.joined_at.timestamp())}:R>",
        "Account created": f"<t:{int(incident.target.created_at.timestamp())}:R>",
        "Messages · 30 days": "21",
    }

    interaction = make_interaction(user=incident.moderator, message=incident.card)
    await view.ban_user.callback(interaction)
    modal = interaction.response.send_modal.await_args.args[0]
    assert modal.reason.value == "Banned following an Active Staff report."
    modal.reason._value = " Repeated harassment. "
    if not can_read_history:
        incident.staff_channel.fetch_message.side_effect = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing read message history",
        )
    await modal.on_submit(make_interaction(user=incident.moderator, message=incident.card))

    incident.guild.ban.assert_awaited_once_with(
        incident.target, reason=f"*by* {incident.moderator.mention} ({incident.moderator.name})\n"
        "**Reason:** Repeated harassment.", delete_message_seconds=86400,
    )
    modlog, = incident.bot.db["modlog"][str(incident.guild.id)][str(incident.target.id)]
    assert modlog["author_id"] == incident.moderator.id
    assert modlog["reason"] == "Repeated harassment."
    assert modlog["jump_url"] == incident.ping.jump_url
    assert incident.card.edit.await_args.kwargs["view"] is None
    assert incident.card.edit.await_args.kwargs["embed"].fields[-1].value == f"Banned by {incident.moderator.mention}"
    incident.unrelated_channel.send.assert_not_awaited()
    incident.staff_channel.fetch_message.assert_awaited_once_with(incident.alert.id)
    staff_edit = incident.alert.edit.await_args.kwargs
    assert staff_edit["embed"].title == RESOLVED_STAFF_PING_TITLE
    assert staff_edit["view"] is None
    incident.alert.add_reaction.assert_awaited_once_with("✅")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_state", ["standalone", "deleted", "fetchable", "other_guild"])
async def test_only_resolvable_replies_to_the_japanese_ping_get_buttons(incident, reply_state):
    source = incident.ping.channel
    if reply_state == "standalone":
        incident.ping.type = discord.MessageType.default
        incident.ping.reference = None
    elif reply_state == "other_guild":
        incident.guild.id += 1
    else:
        incident.ping.reference.resolved = None
        source.fetch_message = AsyncMock(return_value=incident.original) if reply_state == "fetchable" else AsyncMock(
            side_effect=discord_not_found(),
        )

    await incident.ai.on_message(incident.ping)

    if reply_state == "fetchable":
        source.fetch_message.assert_awaited_once_with(incident.original.id)
        incident.ping.reply.assert_awaited_once()
    else:
        incident.ping.reply.assert_not_awaited()
    if reply_state == "other_guild":
        incident.staff_channel.send.assert_not_awaited()
    else:
        incident.staff_channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_role_is_rechecked_on_submit_and_false_alarm_only_closes_local_card(incident):
    view = await open_review(incident)
    moderator = incident.moderator
    click = make_interaction(user=moderator, message=incident.card)
    assert await view.interaction_check(click)
    await view.ban_user.callback(click)
    modal = click.response.send_modal.await_args.args[0]

    roles, moderator.roles = moderator.roles, []
    submit = make_interaction(user=moderator, message=incident.card)
    await modal.on_submit(submit)
    submit.response.send_message.assert_awaited_once()
    assert submit.response.send_message.await_args.kwargs["ephemeral"] is True
    incident.guild.ban.assert_not_awaited()

    moderator.roles = roles
    click = make_interaction(user=moderator, message=incident.card)
    assert await view.interaction_check(click)
    await view.false_alarm.callback(click)
    await modal.on_submit(make_interaction(user=moderator, message=incident.card))
    assert view.is_finished()
    assert incident.card.edit.await_args.kwargs["embed"].fields[-1].value == f"Marked as false alarm by {moderator.mention}"
    incident.guild.ban.assert_not_awaited()
    incident.alert.edit.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_ban_can_be_retried_and_only_one_submission_can_ban(incident):
    view = await open_review(incident)
    incident.guild.ban.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing access")
    await view.submit_ban(make_interaction(user=incident.moderator, message=incident.card), "First attempt")
    incident.card.edit.assert_not_awaited()
    incident.alert.edit.assert_not_awaited()
    assert not view.is_finished()

    started = asyncio.Event()
    finish = asyncio.Event()

    async def ban(*args, **kwargs):
        started.set()
        await finish.wait()

    incident.guild.ban.side_effect = ban
    retry = make_interaction(user=incident.moderator, message=incident.card)
    pending = asyncio.create_task(view.submit_ban(retry, "Retry"))
    other = make_interaction(user=incident.moderator, message=incident.card)
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        await view.submit_ban(other, "Concurrent attempt")
        other.response.send_message.assert_awaited_once()
    finally:
        finish.set()
        await pending
    assert incident.guild.ban.await_count == 2
    incident.card.edit.assert_awaited_once()
    incident.alert.edit.assert_awaited_once()
