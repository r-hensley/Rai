import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs import general as general_module


SP_SERVER_ID = general_module.SP_SERVER_ID
HARDCORE_ROLE = SimpleNamespace(id=general_module.SP_HARDCORE_ROLE_ID)
OTHER_ROLE = SimpleNamespace(id=1)


def make_setup(**config):
    thread = Mock(id=777, archived=False, locked=True)
    thread.add_user = AsyncMock()
    thread.remove_user = AsyncMock()
    thread.send = AsyncMock(side_effect=[SimpleNamespace(id=555), SimpleNamespace(id=556)])
    thread.get_partial_message.return_value.delete = AsyncMock()
    bot_channel = Mock(id=general_module.SP_BOT_CHANNEL_ID)
    guild = Mock(id=SP_SERVER_ID)
    guild.get_thread.side_effect = {777: thread}.get
    guild.get_channel.side_effect = {general_module.SP_BOT_CHANNEL_ID: bot_channel}.get
    cog = object.__new__(general_module.General)
    cog.hardcore_agreement_lock = asyncio.Lock()
    cog.bot = SimpleNamespace(
        db={"hardcore": {str(SP_SERVER_ID): {"agreement_thread": 777, **config}}},
        get_guild=lambda guild_id: guild if guild_id == SP_SERVER_ID else None,
    )
    return cog, cog.bot.db["hardcore"][str(SP_SERVER_ID)], guild, thread, bot_channel


def member(guild, roles, *, pending=False):
    return SimpleNamespace(id=42, guild=guild, roles=roles, pending=pending, mention="<@42>",
                           remove_roles=AsyncMock())


@pytest.mark.asyncio
async def test_onboarding_role_reposts_the_explanation_and_pings_briefly():
    cog, config, guild, thread, _ = make_setup(agreement_message=500)
    before, after = member(guild, []), member(guild, [HARDCORE_ROLE])

    await cog.on_member_update(before, after)
    await cog.on_member_update(before, after)

    thread.add_user.assert_awaited_once_with(after)
    thread.get_partial_message.assert_called_once_with(500)
    explanation, ping = thread.send.await_args_list
    assert explanation.args == (general_module.HARDCORE_AGREEMENT_TEXT,)
    assert explanation.kwargs["view"].children[0].custom_id == general_module.HARDCORE_AGREE_CUSTOM_ID
    assert ping.args[0].startswith("<@42>") and ping.kwargs["delete_after"]
    assert config["agreement_message"] == 555
    assert config["agreement_pending"]["42"] > discord.utils.utcnow().timestamp()


@pytest.mark.asyncio
@pytest.mark.parametrize("before_pending, config", [
    (False, {"agreement_done": {"42": 1}}),  # agreed earlier or used ;hc
    (True, {}),  # still in rules screening: wait for pending to clear
])
async def test_role_without_needed_agreement_opens_no_thread(before_pending, config):
    cog, _, guild, thread, _ = make_setup(**config)
    after = member(guild, [HARDCORE_ROLE], pending=before_pending)

    await cog.on_member_update(member(guild, []), after)

    thread.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_agree_button_records_agreement_and_ends_thread_access():
    cog, config, guild, thread, _ = make_setup(agreement_pending={"42": 0})
    interaction = SimpleNamespace(
        type=discord.InteractionType.component,
        data={"custom_id": general_module.HARDCORE_AGREE_CUSTOM_ID},
        user=SimpleNamespace(id=42), guild=guild,
        response=SimpleNamespace(send_message=AsyncMock()),
    )

    await cog.on_interaction(interaction)
    await cog.on_interaction(interaction)

    assert config["agreement_pending"] == {} and "42" in config["agreement_done"]
    thread.remove_user.assert_awaited_once()
    assert thread.remove_user.await_args.args[0].id == 42
    replies = [call.args[0] for call in interaction.response.send_message.await_args_list]
    assert replies[0].startswith("Hardcore is on now.") and replies[1].startswith("You don't need")


@pytest.mark.asyncio
async def test_expired_agreement_removes_role_and_falls_back_to_bot_channel(monkeypatch):
    cog, config, guild, thread, bot_channel = make_setup(
        agreement_pending={"42": 0, "43": 2 ** 40})
    target = member(guild, [HARDCORE_ROLE, OTHER_ROLE])
    guild.get_member.side_effect = {42: target}.get
    sent = []

    async def safe_send(destination, text):
        if destination is target:
            raise discord.Forbidden(Mock(status=403, reason="Forbidden"), "DMs closed")
        sent.append((destination, text))

    monkeypatch.setattr(general_module.utils, "safe_send", safe_send)

    await general_module.General.expire_hardcore_agreements.coro(cog)

    target.remove_roles.assert_awaited_once_with(HARDCORE_ROLE)
    assert list(config["agreement_pending"]) == ["43"]
    assert "42" not in config.get("agreement_done", {})
    [(destination, text)] = sent
    assert destination is bot_channel and text.startswith("<@42> ") and "`;hc`" in text
