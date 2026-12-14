from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ext import commands

from cogs import submod
from tests.discord_fakes import make_bot, make_context, make_guild, make_interaction, make_member, make_role


@pytest.fixture
def banh_case(monkeypatch):
    def make_case(*, role_id=submod.SP_TRIAL_ROLE_ID, admin=False):
        guild = make_guild(guild_id=submod.SP_SERV_ID, ban=AsyncMock())
        guild.me = make_member(member_id=999999999999999999, guild=guild, top_role=10)
        author = make_member(member_id=111111111111111111, guild=guild,
                             roles=[make_role(role_id=role_id, guild=guild)])
        target = make_member(member_id=222222222222222222, guild=guild, top_role=1,
                             joined_at=discord.utils.utcnow() - timedelta(days=730), send=AsyncMock())
        bot = make_bot(db={'modlog': {}})
        interaction = make_interaction(guild=guild, user=author)
        ctx = make_context(guild=guild, author=author, bot=bot, channel=interaction.channel,
                           interaction=interaction)
        send = AsyncMock()
        monkeypatch.setattr(submod.hf.here, 'bot', bot)
        monkeypatch.setattr(submod.hf, 'admin_check', lambda _: admin)
        monkeypatch.setattr(submod.hf, 'submod_check', lambda _: False)
        monkeypatch.setattr(submod.utils, 'safe_send', send)
        monkeypatch.setattr(commands.Context, 'from_interaction', AsyncMock(return_value=ctx))
        return SimpleNamespace(cog=submod.Submod(bot), ctx=ctx, guild=guild, target=target,
                               interaction=interaction, send=send)

    return make_case


async def invoke_slash(case):
    command = case.cog.slash_cmd_banh
    case.interaction.permissions = discord.Permissions.none()
    case.interaction.app_permissions = discord.Permissions(ban_members=True)
    assert await command._check_can_run(case.interaction)
    await command.callback(case.cog, case.interaction, member=case.target)


@pytest.mark.asyncio
@pytest.mark.parametrize('role_id', [submod.SP_TRIAL_ROLE_ID, submod.SP_SERVER_STAFF_ROLE_ID])
@pytest.mark.parametrize('slash', [True, False])
async def test_staff_can_ban_longtime_accounts_and_are_named_in_the_record(banh_case, role_id, slash):
    case = banh_case(role_id=role_id)
    if slash:
        await invoke_slash(case)
        case.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    else:
        case.ctx.interaction = None
        await case.cog.prefix_cmd_banh.callback(case.cog, case.ctx, args_in=case.target.mention)

    case.guild.ban.assert_awaited_once()
    assert case.guild.ban.await_args.args == (case.target,)
    assert case.guild.ban.await_args.kwargs['delete_message_seconds'] == 86400
    assert case.ctx.author.mention in case.guild.ban.await_args.kwargs['reason']
    assert case.target.send.await_args.kwargs['embed'].description == submod.hf.HACKED_ACCOUNT_BAN_REASON

    records = case.ctx.bot.db['modlog'][str(case.guild.id)][str(case.target.id)]
    assert len(records) == 1
    assert records[0]['author_id'] == case.ctx.author.id
    assert records[0]['type'] == 'Ban'

    case.send.assert_awaited_once()
    assert case.send.await_args.args[1] == f"✅ {case.ctx.author.mention} banned {case.target} ({case.target.id}) as hacked."
    assert case.send.await_args.kwargs['allowed_mentions'].to_dict()['parse'] == []
    assert case.send.await_args.kwargs.get('ephemeral', False) == slash


@pytest.mark.asyncio
async def test_banh_still_requires_the_bots_ban_permission(banh_case):
    case = banh_case()
    case.interaction.app_permissions = discord.Permissions.none()
    with pytest.raises(discord.app_commands.BotMissingPermissions):
        await case.cog.slash_cmd_banh._check_can_run(case.interaction)


@pytest.mark.asyncio
@pytest.mark.parametrize('admin', [False, True])
async def test_an_unlisted_role_needs_existing_admin_access(banh_case, admin):
    case = banh_case(role_id=444444444444444444, admin=admin)

    await invoke_slash(case)

    assert case.guild.ban.await_count == int(admin)


@pytest.mark.asyncio
async def test_staff_cannot_ban_someone_above_rai(banh_case):
    case = banh_case()
    case.target.top_role = case.guild.me.top_role + 1

    await invoke_slash(case)

    case.guild.ban.assert_not_awaited()
    case.target.send.assert_not_awaited()
