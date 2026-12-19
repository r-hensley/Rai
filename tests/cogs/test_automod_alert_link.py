from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs import events as events_module
from tests.discord_fakes import make_bot

ALERT = discord.AutoModRuleActionType.send_alert_message
TIMEOUT = discord.AutoModRuleActionType.timeout


def make_execution(guild, member, rule, action, alert_message_id=None):
    return SimpleNamespace(
        guild=guild,
        member=member,
        fetch_rule=AsyncMock(return_value=rule),
        action=action,
        alert_system_message_id=alert_message_id,
        rule_id=rule.id,
        rule_trigger_type=discord.AutoModRuleTriggerType.keyword,
        content="who gave u that",
        matched_content="that",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("alert_first", [True, False])
async def test_automod_timeout_entry_links_alert_in_either_event_order(monkeypatch, alert_first):
    bot = make_bot(db={"modlog": {"1": {"channel": None}}})
    monkeypatch.setattr(events_module.hf.here, "bot", bot)
    guild = SimpleNamespace(id=1, me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True)))
    member = SimpleNamespace(id=42)
    alert_action = SimpleNamespace(type=ALERT, channel_id=808)
    timeout_action = SimpleNamespace(type=TIMEOUT, duration=timedelta(days=7))
    rule = SimpleNamespace(id=5, name="Slurs and others", actions=[alert_action, timeout_action])
    alert = make_execution(guild, member, rule, alert_action, alert_message_id=900)
    timeout = make_execution(guild, member, rule, timeout_action)
    cog = events_module.Events(bot)

    for execution in ([alert, timeout] if alert_first else [timeout, alert]):
        await cog.on_automod_action(execution)

    [entry] = bot.db["modlog"]["1"]["42"]
    assert entry["type"] == "AutoMod Timeout"
    assert entry["jump_url"] == "https://discord.com/channels/1/808/900"
    assert not cog.automod_alert_urls and not cog.automod_timeout_entries
