from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs import message as message_module


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_starter", "content", "expected_id"),
    [
        (False, "<@100000000000000001> Replying to reports has changed.", None),
        (False, "Sent to the reporter. <@100000000000000001>", None),
        (False, ">>> <@100000000000000001>: Please check 100000000000000002.", "100000000000000002"),
        (True, "Report from <@100000000000000001>\n**__Recent reports:__** <@100000000000000002>",
         "100000000000000001"),
    ],
)
async def test_report_modlogs_scan_only_the_starter_and_quoted_relays(is_starter, content, expected_id):
    bot_user = SimpleNamespace(id=message_module.MODBOT_ID)
    thread = Mock(spec=discord.Thread, id=42, owner=bot_user)
    modlog = object()
    cog = SimpleNamespace(bot=SimpleNamespace(get_command=Mock(return_value=modlog)))
    msg = SimpleNamespace(
        id=thread.id if is_starter else 43,
        channel=thread,
        author=bot_user,
        content=content,
        guild=SimpleNamespace(get_member=Mock(return_value=object())),
        get_ctx=AsyncMock(),
        ctx=SimpleNamespace(invoke=AsyncMock()),
    )

    await message_module.Message.post_modlog_in_reports.__wrapped__(cog, msg)

    if expected_id is None:
        msg.get_ctx.assert_not_awaited()
        msg.ctx.invoke.assert_not_awaited()
    else:
        msg.ctx.invoke.assert_awaited_once_with(modlog, id_in=expected_id)
