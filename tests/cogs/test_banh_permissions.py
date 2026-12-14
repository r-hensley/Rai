from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from discord.ext import commands

from cogs import submod
from tests.discord_fakes import make_bot, make_context, make_guild, make_interaction, make_member, make_role


NOW = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)
INCIDENT = NOW - timedelta(hours=24)


def record_messages(case, *timestamps, cached=True, tracked=True):
    for timestamp in timestamps:
        if cached:
            case.ctx.bot.message_queue.append(submod.hf.MiniMessage(
                discord.utils.time_snowflake(timestamp), '', case.target.id, case.ctx.channel.id, case.guild.id,
            ))
        if tracked:
            day = case.stats['messages'].setdefault(timestamp.strftime('%Y%m%d'), {})
            channels = day.setdefault(str(case.target.id), {'channels': {}})['channels']
            channel_id = str(case.ctx.channel.id)
            channels[channel_id] = channels.get(channel_id, 0) + 1


def record_burst(case):
    record_messages(case, INCIDENT, INCIDENT + timedelta(minutes=1))


@pytest.fixture
def banh_case(monkeypatch):
    def make_case(*, role_id=submod.SP_TRIAL_ROLE_ID, age=8, admin=False):
        guild = make_guild(guild_id=submod.SP_SERV_ID, ban=AsyncMock())
        guild.me = make_member(member_id=999999999999999999, guild=guild, top_role=10)
        author = make_member(member_id=111111111111111111, guild=guild,
                             roles=[make_role(role_id=role_id, guild=guild)])
        target = make_member(member_id=222222222222222222, guild=guild, top_role=1,
                             joined_at=NOW - timedelta(days=age), send=AsyncMock())
        http = SimpleNamespace(request=AsyncMock(side_effect=AssertionError('Unexpected Discord search')))
        stats = {'enable': True, 'messages': {}}
        bot = make_bot(http=http, stats={str(guild.id): stats}, message_queue=submod.hf.MessageQueue())
        interaction = make_interaction(guild=guild, user=author)
        ctx = make_context(guild=guild, author=author, bot=bot, channel=interaction.channel,
                           interaction=interaction)
        monkeypatch.setattr(submod.discord.utils, 'utcnow', lambda: NOW)
        monkeypatch.setattr(submod.hf, 'admin_check', lambda _: admin)
        monkeypatch.setattr(submod.hf, 'submod_check', lambda _: False)
        monkeypatch.setattr(submod.hf, 'ModlogEntry', Mock())
        monkeypatch.setattr(submod.utils, 'safe_send', AsyncMock())
        monkeypatch.setattr(commands.Context, 'from_interaction', AsyncMock(return_value=ctx))
        return SimpleNamespace(cog=submod.Submod(bot), ctx=ctx, guild=guild, target=target,
                               interaction=interaction, http=http, stats=stats)

    return make_case


async def invoke_slash(case):
    command = case.cog.slash_cmd_banh
    case.interaction.permissions = discord.Permissions.none()
    case.interaction.app_permissions = discord.Permissions(ban_members=True)
    assert await command._check_can_run(case.interaction)
    await command.callback(case.cog, case.interaction, member=case.target)


@pytest.mark.asyncio
@pytest.mark.parametrize('role_id', [submod.SP_TRIAL_ROLE_ID, submod.SP_SERVER_STAFF_ROLE_ID])
async def test_staff_without_ban_members_can_ban_through_day_seven(banh_case, role_id):
    case = banh_case(role_id=role_id, age=7)

    await invoke_slash(case)

    case.guild.ban.assert_awaited_once()
    case.http.request.assert_not_awaited()
    case.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)


@pytest.mark.asyncio
async def test_banh_still_requires_the_bots_ban_permission(banh_case):
    case = banh_case(age=2)
    case.interaction.app_permissions = discord.Permissions.none()
    with pytest.raises(discord.app_commands.BotMissingPermissions):
        await case.cog.slash_cmd_banh._check_can_run(case.interaction)


@pytest.mark.asyncio
async def test_burst_at_24_hour_and_one_minute_boundaries(banh_case):
    case = banh_case()
    record_burst(case)
    case.stats['member_totals'] = {str(case.target.id): 100}

    await invoke_slash(case)

    case.http.request.assert_not_awaited()
    case.guild.ban.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('older_post', [NOW - timedelta(days=29), INCIDENT - timedelta(seconds=1)])
async def test_tracked_posts_outside_the_burst_block_the_ban_when_evicted(banh_case, older_post):
    case = banh_case()
    record_burst(case)
    record_messages(case, older_post, cached=False)

    await invoke_slash(case)

    case.http.request.assert_not_awaited()
    case.guild.ban.assert_not_awaited()
    case.target.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_burst_can_cross_midnight_when_both_daily_counts_match(banh_case):
    case = banh_case()
    midnight = NOW.replace(hour=0)
    record_messages(case, midnight - timedelta(seconds=30), midnight + timedelta(seconds=30))

    await invoke_slash(case)

    case.guild.ban.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('missing_data', ['disabled', 'no stats', 'no cache', 'counts missing'])
async def test_staff_cannot_ban_when_the_cache_and_stats_cannot_be_matched(banh_case, missing_data):
    case = banh_case()
    record_burst(case)
    if missing_data == 'disabled':
        case.stats['enable'] = False
    elif missing_data == 'no stats':
        del case.stats['messages']
    elif missing_data == 'no cache':
        case.ctx.bot.message_queue = None
    else:
        case.stats['messages'].clear()

    await invoke_slash(case)

    case.guild.ban.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_earlier_post_in_the_24_hour_window_blocks_a_later_cluster(banh_case):
    case = banh_case()
    record_burst(case)
    record_messages(case, INCIDENT + timedelta(seconds=61))

    await invoke_slash(case)

    case.guild.ban.assert_not_awaited()
    case.target.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('offsets', [
    (), (-30,), (-30, -28), (-24 * 60 - 1, -24 * 60),
])
async def test_staff_cannot_ban_older_accounts_without_a_recent_burst(banh_case, offsets):
    case = banh_case()
    record_messages(case, *(NOW + timedelta(minutes=offset) for offset in offsets))

    await invoke_slash(case)

    case.guild.ban.assert_not_awaited()
    case.target.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_active_antispam_incident_cannot_bypass_the_burst_check(banh_case):
    case = banh_case()
    timeout = NOW + timedelta(minutes=35)
    case.target.timed_out_until = timeout
    case.ctx.bot.db['modlog'] = {str(case.guild.id): {str(case.target.id): [{
        'type': 'Mute',
        'antispam_incident_id': str(discord.utils.time_snowflake(NOW - timedelta(minutes=25))),
        'antispam_timeout_until': timeout.isoformat(),
    }]}}

    await invoke_slash(case)

    case.guild.ban.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('admin', [False, True])
async def test_an_unlisted_role_needs_existing_admin_access(banh_case, admin):
    case = banh_case(role_id=444444444444444444, admin=admin)

    await invoke_slash(case)

    assert case.guild.ban.await_count == int(admin)
    case.http.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_prefix_command_applies_the_same_inactivity_rule(banh_case):
    case = banh_case(role_id=submod.SP_SERVER_STAFF_ROLE_ID)
    case.ctx.interaction = None
    command = case.cog.prefix_cmd_banh

    await command.callback(case.cog, case.ctx, args_in=case.target.mention)
    case.guild.ban.assert_not_awaited()

    record_burst(case)
    await command.callback(case.cog, case.ctx, args_in=case.target.mention)
    case.guild.ban.assert_awaited_once()
