from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs import channel_mods, general, logger, message, submod
from cogs.utils import ciri, helper_functions as hf


pytestmark = pytest.mark.asyncio

TARGET = 111111111111111111


@pytest.mark.parametrize(("command", "kwargs", "expected"), [
    (submod.Submod.warn, {"args": f"{TARGET} reason -s"}, f",warn {TARGET} reason -s"),
    (channel_mods.ChannelMods.log, {"args": f"{TARGET} reason"}, f",log {TARGET} reason"),
    (channel_mods.ChannelMods.mute, {"args": f"2h3s <@{TARGET}> reason"}, f",mute {TARGET} 2h3s reason"),
    (general.General.voicemute, {"args": f"2h {TARGET} reason"}, f",vm {TARGET} reason"),
    (submod.Submod.prefix_cmd_ban, {"args_in": f"{TARGET} reason"}, f",ban {TARGET} -d 0 reason"),
])
async def test_rai_commands_send_two_messages_and_stop(monkeypatch, command, kwargs, expected):
    send = AsyncMock()
    monkeypatch.setattr(ciri.utils, "safe_send", send)
    ctx = SimpleNamespace(guild=SimpleNamespace(id=hf.JP_SERVER_ID, me=object()),
                          author=object(), command=command, interaction=None)

    # A missing cog would fail if the callback tried to perform the moderation action.
    await command.callback(None, ctx, **kwargs)

    first, second = send.await_args_list
    assert "Please use Ciri's" in first.args[1]
    assert second.args == (ctx, f"```\n{expected}\n```")
    if command is general.General.voicemute:
        assert "takes no duration" in first.args[1]


@pytest.mark.parametrize(("action", "before", "after", "event", "length"), [
    (discord.AuditLogAction.kick, {}, {}, "Kick", None),
    (discord.AuditLogAction.member_update, {}, {"mute": True}, "Voice Mute", None),
    (discord.AuditLogAction.member_update, {}, {"timed_out_until": timedelta(minutes=5)}, "Timeout", "5m"),
    (discord.AuditLogAction.member_update, {"mute": True}, {"mute": False}, None, None),
    (discord.AuditLogAction.member_update, {}, {"deaf": True}, None, None),
])
async def test_ciri_audit_actions(monkeypatch, action, before, after, event, length):
    now = discord.utils.utcnow()
    guild = SimpleNamespace(id=hf.JP_SERVER_ID)
    state = {str(guild.id): {"channel": None}}
    monkeypatch.setattr(hf.here, "bot", SimpleNamespace(db={"modlog": state}))
    entry = SimpleNamespace(
        guild=guild, user_id=ciri.CIRI_ID, target=discord.Object(TARGET),
        action=action, reason="test reason", created_at=now,
        before=SimpleNamespace(**before),
        after=SimpleNamespace(**{k: now + v if isinstance(v, timedelta) else v for k, v in after.items()}),
    )

    await logger.Logger.on_audit_log_entry_create(None, entry)
    entry.user_id = 2
    await logger.Logger.on_audit_log_entry_create(None, entry)

    entries = state[str(guild.id)].get(str(TARGET), [])
    if event is None:
        assert entries == []
    else:
        assert [(e["type"], e["reason"], e["length"], e["author_id"]) for e in entries] == [
            (event, "test reason", length, ciri.CIRI_ID),
        ]


@pytest.mark.parametrize(("command", "event", "silent"), [
    (f",warn {TARGET} reason", "Warning", False),
    (f",warn --silent {TARGET} reason", "Log", True),
    (f",warn {TARGET} reason -s", "Log", True),
    (f",log {TARGET} {TARGET} reason", "Log", True),
])
async def test_ciri_warning_forms(monkeypatch, command, event, silent):
    state = {}
    monkeypatch.setattr(hf.here, "bot", SimpleNamespace(db={"modlog": state}))
    msg = SimpleNamespace(
        guild=SimpleNamespace(id=hf.JP_SERVER_ID, get_member=lambda user_id: discord.Object(user_id)),
        content=command, get_ctx=AsyncMock(),
        ctx=SimpleNamespace(author=discord.Object(42), message=None),
    )

    await message.Message.log_ciri_warnings.__wrapped__(None, msg)

    [entry] = state[str(hf.JP_SERVER_ID)][str(TARGET)]
    assert (entry["type"], entry["silent"], entry["reason"]) == (event, silent, "reason")
