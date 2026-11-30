from unittest.mock import AsyncMock, Mock

import pytest

from cogs import admin
from tests.discord_fakes import make_bot, make_context, make_guild, make_role


ROLE_ID = 1577022613673353326
ROLE_NAME = "5 Star Learner"


@pytest.fixture
def sar(monkeypatch):
    role = make_role(role_id=ROLE_ID, name=ROLE_NAME)
    guild = make_guild(roles=[role])
    config = {"5": [ROLE_ID], "6": [ROLE_ID]}
    bot = make_bot(db={"SAR": {str(guild.id): config}}, get_command=Mock())
    cog = admin.Admin(bot)
    ctx = make_context(guild=guild)
    send = AsyncMock()
    monkeypatch.setattr(admin.utils, "safe_send", send)
    return cog, ctx, config, send


@pytest.mark.asyncio
@pytest.mark.parametrize("argument", [f"5 <@&{ROLE_ID}>", f"5 {ROLE_ID}", f"5 {ROLE_NAME}"])
async def test_rsar_removes_role_from_the_requested_group(sar, argument):
    cog, ctx, config, send = sar

    await cog.rsar.callback(cog, ctx, role_name=argument)

    assert config == {"5": [], "6": [ROLE_ID]}
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("argument", [ROLE_NAME, str(ROLE_ID), f"<@&{ROLE_ID}>"])
async def test_rsar_without_group_removes_role_from_all_groups(sar, argument):
    cog, ctx, config, send = sar

    await cog.rsar.callback(cog, ctx, role_name=argument)

    assert config == {"5": [], "6": []}
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_rsar_with_unknown_group_leaves_other_groups_alone(sar):
    cog, ctx, config, send = sar

    await cog.rsar.callback(cog, ctx, role_name=f"7 <@&{ROLE_ID}>")

    assert config == {"5": [ROLE_ID], "6": [ROLE_ID]}
    send.assert_awaited_once_with(ctx, "Role not found in group 7")


@pytest.mark.asyncio
async def test_rsar_rejects_unrecognized_role_input(sar):
    cog, ctx, config, send = sar

    await cog.rsar.callback(cog, ctx, role_name=f"unrecognized {ROLE_ID}")

    assert config == {"5": [ROLE_ID], "6": [ROLE_ID]}
    send.assert_awaited_once_with(ctx, "Role not found")


@pytest.mark.asyncio
async def test_asar_adds_role_by_mention(sar):
    cog, ctx, config, send = sar
    config.clear()

    await cog.asar.callback(cog, ctx, "5", f"<@&{ROLE_ID}>")

    assert config == {"5": [ROLE_ID]}
    send.assert_awaited_once()
