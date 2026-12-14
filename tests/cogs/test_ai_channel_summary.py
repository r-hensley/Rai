from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from cogs.utils import helper_functions as _helper_functions  # noqa: F401
from cogs.ai import AI, SUMMARY_DIVIDER, fake_jump_url_for_time
from tests.discord_fakes import make_bot, make_channel, make_guild, make_message


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_header", [
    "**4-Hour Summary**\nSource Channel ID: {channel_id}",
    "-----------------\n[<t:1797264000:f>]({url}/111) to [<t:1797278400:f>]({url}/222)",
    "-----------------\n<t:1797264000:f> to <t:1797278400:f> · [Start]({url}/111) · [End]({url}/222)",
])
async def test_summary_posts_standalone_timestamps_and_reads_previous_formats(previous_header):
    guild = make_guild()
    source = Mock(spec=discord.TextChannel, id=123, guild=guild)
    destination = make_channel(guild=guild, channel_id=456)
    source_url = f"https://discord.com/channels/{guild.id}/{source.id}"
    other_url = f"https://discord.com/channels/{guild.id}/789"
    start = datetime(2026, 12, 14, 16, tzinfo=timezone.utc)
    end = start + timedelta(hours=4)

    cog = AI.__new__(AI)
    cog.bot = make_bot()
    topic_message = make_message(guild=guild, message_id=333)
    cog.collect_threaded_summary_messages = AsyncMock(return_value=([topic_message], "New transcript", False))
    cog.chat_completion_text = AsyncMock(return_value=(
        '{"topics": [{"title": "A topic", "summary": "A recap", "start_message_id": 333}]}'
    ))

    previous = previous_header.format(channel_id=source.id, url=source_url) + "\n\nPrevious topic"
    unrelated = (
        f"{SUMMARY_DIVIDER}\n<t:1797264000:f> to <t:1797278400:f>"
        f" · [Start]({other_url}/111) · [End]({other_url}/222)"
        f"\n\n**Other topic**\n[Reference]({source_url}/333)"
    )
    destination._fake_history_messages.extend(
        make_message(author=cog.bot.user, channel=destination, message_id=message_id, content=content)
        for message_id, content in [(3, unrelated), (2, "Previous continuation"), (1, previous)]
    )

    summary = await cog.build_channel_summary(source, destination, start, end)

    assert summary.splitlines()[1] == (
        "<t:1797264000:f> to <t:1797278400:f>"
        f" · [Start]({fake_jump_url_for_time(source, start)})"
        f" · [End]({fake_jump_url_for_time(source, end)})"
    )
    assert f"Started: {topic_message.jump_url}" in summary
    prompt = cog.chat_completion_text.await_args.kwargs["messages"][1]["content"]
    assert f"{previous}\nPrevious continuation\n\n" in prompt
    assert "Other topic" not in prompt
