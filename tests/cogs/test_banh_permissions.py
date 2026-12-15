import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from discord.ext import commands

from cogs import submod
from tests.discord_fakes import make_bot, make_context, make_guild, make_interaction, make_member, make_role


@pytest.mark.asyncio
async def test_submod_reload_refreshes_a_stale_ban_helper(monkeypatch):
    bot = make_bot(add_cog=AsyncMock())
    reload_module = Mock()
    setup_helpers = Mock()
    monkeypatch.delattr(submod.hf, 'is_automated_timeout_log')
    monkeypatch.setattr(submod.importlib, 'reload', reload_module)
    monkeypatch.setattr(submod.hf, 'setup', setup_helpers)

    await submod.setup(bot)

    reload_module.assert_called_once_with(submod.hf)
    setup_helpers.assert_called_once_with(bot=bot, loop=asyncio.get_running_loop())
    bot.add_cog.assert_awaited_once()


@pytest.fixture
def banh_case(monkeypatch):
    def make_case(*, role_id=submod.SP_TRIAL_ROLE_ID, admin=False):
        guild = make_guild(guild_id=submod.SP_SERV_ID, ban=AsyncMock())
        guild.me = make_member(member_id=999999999999999999, guild=guild, top_role=10)
        author = make_member(member_id=111111111111111111, guild=guild,
                             roles=[make_role(role_id=role_id, guild=guild)])
        target = make_member(member_id=222222222222222222, guild=guild, top_role=1,
                             joined_at=discord.utils.utcnow() - timedelta(days=730), send=AsyncMock(),
                             timed_out_until=None)

        async def edit_member(*, timed_out_until, reason):
            target.timed_out_until = timed_out_until

        target.edit = AsyncMock(side_effect=edit_member)
        guild.fetch_member = AsyncMock(return_value=target)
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


def give_active_timeout(case):
    started_at = discord.utils.utcnow().replace(second=0, microsecond=0) - timedelta(minutes=30)
    expires_at = started_at + timedelta(hours=1)
    case.target.timed_out_until = expires_at
    active = {
        'type': 'Mute', 'reason': 'Antispam: Repeated spam', 'length': '1h',
        'date': started_at.strftime('%Y/%m/%d %H:%M UTC'), 'author_id': case.ctx.bot.user.id,
        'antispam_incident_id': '555555555555555555', 'antispam_timeout_until': expires_at.isoformat(),
    }
    older = active | {
        'date': (started_at - timedelta(days=1)).strftime('%Y/%m/%d %H:%M UTC'),
        'antispam_incident_id': '444444444444444444',
        'antispam_timeout_until': (expires_at - timedelta(days=1)).isoformat(),
    }
    entries = [older, active]
    case.ctx.bot.db['modlog'][str(case.guild.id)] = {str(case.target.id): entries}
    return expires_at, entries


def forbidden(message='Missing permissions'):
    return discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), message)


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
    previous_logs = [{'type': kind} for kind in ('AutoMod Timeout', 'Warning', 'Mute', 'Timeout')]
    records = previous_logs.copy()
    case.ctx.bot.db['modlog'][str(case.guild.id)] = {str(case.target.id): records}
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
    case.target.edit.assert_not_awaited()

    assert records[:-1] == previous_logs
    assert records[-1]['type'] == 'Ban'
    assert records[-1]['author_id'] == case.ctx.author.id

    case.send.assert_awaited_once()
    assert case.send.await_args.args[1] == f"✅ {case.ctx.author.mention} banned {case.target} ({case.target.id}) as hacked."
    assert case.send.await_args.kwargs['allowed_mentions'].to_dict()['parse'] == []
    assert case.send.await_args.kwargs.get('ephemeral', False) == slash


@pytest.mark.asyncio
async def test_prefix_banh_as_a_reply_removes_only_the_linked_timeout(banh_case):
    case = banh_case()
    case.ctx.interaction = None
    case.ctx.message.reference = SimpleNamespace(message_id=555555555555555555)
    linked = {'type': 'Mute', 'antispam_incident_id': '555555555555555555', 'reason': 'Repeated spam'}
    unrelated = linked | {'antispam_incident_id': '444444444444444444'}
    manual = {
        'type': 'Mute', 'reason': 'Final warning', 'author_id': case.ctx.author.id,
        'jump_url': 'https://discord.com/channels/111/222/555555555555555555',
    }
    records = [unrelated, linked, manual]
    case.ctx.bot.db['modlog'][str(case.guild.id)] = {str(case.target.id): records}

    await case.cog.prefix_cmd_banh.callback(case.cog, case.ctx, args_in=case.target.mention)

    assert records[:-1] == [unrelated, manual]
    assert records[-1]['type'] == 'Ban'


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['antispam', 'legacy antispam', 'moderator'])
async def test_banh_clears_the_active_timeout_and_preserves_manual_history(banh_case, source):
    case = banh_case()
    _, entries = give_active_timeout(case)
    older, active = entries
    if source != 'antispam':
        del active['antispam_incident_id'], active['antispam_timeout_until']
    if source == 'moderator':
        active.update(author_id=case.ctx.author.id, reason='Final warning')

    async def ban(*args, **kwargs):
        assert case.target.timed_out_until is None

    case.guild.ban.side_effect = ban

    await invoke_slash(case)

    case.target.edit.assert_awaited_once()
    assert case.target.edit.await_args.kwargs['timed_out_until'] is None
    assert entries[:-1] == ([older, active] if source == 'moderator' else [older])
    assert entries[-1]['type'] == 'Ban'


@pytest.mark.asyncio
@pytest.mark.parametrize('newer_timeout', [False, True])
async def test_failed_banh_restores_the_original_timeout_unless_replaced(banh_case, newer_timeout):
    case = banh_case()
    original_expiry, entries = give_active_timeout(case)
    previous_logs = entries.copy()
    replacement_expiry = original_expiry + timedelta(hours=1)

    async def ban(*args, **kwargs):
        assert case.target.timed_out_until is None
        if newer_timeout:
            case.target.timed_out_until = replacement_expiry
        raise forbidden()

    case.guild.ban.side_effect = ban

    await invoke_slash(case)

    edits = [call.kwargs['timed_out_until'] for call in case.target.edit.await_args_list]
    assert edits == ([None] if newer_timeout else [None, original_expiry])
    assert case.target.timed_out_until == (replacement_expiry if newer_timeout else original_expiry)
    assert entries == previous_logs


@pytest.mark.asyncio
async def test_banh_reports_a_timeout_it_could_not_clear_and_still_bans(banh_case):
    case = banh_case()
    expires_at, entries = give_active_timeout(case)
    previous_logs = entries.copy()
    case.target.edit.side_effect = forbidden()

    await invoke_slash(case)

    case.guild.ban.assert_awaited_once()
    assert case.target.timed_out_until == expires_at
    assert entries[:-1] == previous_logs
    assert "couldn't clear" in case.send.await_args_list[0].args[1]


@pytest.mark.asyncio
async def test_banh_reports_both_failures_if_it_cannot_restore_the_timeout(banh_case):
    case = banh_case()
    _, entries = give_active_timeout(case)
    previous_logs = entries.copy()
    case.guild.ban.side_effect = forbidden('Ban denied')
    clear_timeout = case.target.edit.side_effect

    async def edit_member(*, timed_out_until, reason):
        if timed_out_until is not None:
            raise forbidden()
        await clear_timeout(timed_out_until=timed_out_until, reason=reason)

    case.target.edit.side_effect = edit_member

    await invoke_slash(case)

    failure = case.send.await_args_list[0].args[1]
    assert 'Failed to ban' in failure
    assert 'Ban denied' in failure
    assert "couldn't restore the original timeout" in failure
    assert entries == previous_logs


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
