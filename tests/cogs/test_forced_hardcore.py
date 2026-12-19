import sqlite3
import sys
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from tests.discord_fakes import make_guild, make_member, make_message, make_role
from tests.discord_fakes import make_bot, make_category


_previous_rai_module = sys.modules.get("Rai")
if _previous_rai_module is None:
    rai_stub = types.ModuleType("Rai")
    rai_stub.Rai = type("Rai", (), {})
    sys.modules["Rai"] = rai_stub

try:
    from cogs import cnserver as cnserver_module  # noqa: E402
    from cogs import message as message_module  # noqa: E402
finally:
    if _previous_rai_module is None:
        sys.modules.pop("Rai", None)


SP_SERVER_ID = message_module.SP_SERVER_ID
TARGET_CHANNEL_ID = 1488588234471772230
TARGET_ROLE_ID = 1531353542084923572
STANDARD_HARDCORE_ROLE_ID = message_module.SP_HARDCORE_ROLE_IDS[0]
NIGHTMARE_HARDCORE_ROLE_ID = message_module.SP_NIGHTMARE_HARDCORE_ROLE_ID


def make_hardcore_message(
        *,
        guild_id=SP_SERVER_ID,
        channel_id=TARGET_CHANNEL_ID,
        role_ids=(),
        content="This is a sufficiently long test message.",
        category_id=999,
):
    roles = {
        role_id: make_role(role_id=role_id)
        for role_id in role_ids
    }
    category = make_category(category_id=category_id)
    guild = make_guild(
        guild_id=guild_id,
        categories=[category],
        roles=roles.values(),
    )
    channel = Mock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.category = category
    channel.guild = guild
    author = make_member(
        guild=guild,
        roles=list(roles.values()),
    )
    msg = Mock(spec=discord.Message)
    msg.guild = guild
    msg.channel = channel
    msg.author = author
    msg.content = content
    msg.reference = None
    return msg


def structured_rule(**overrides):
    rule = {
        "guild_id": SP_SERVER_ID,
        "channel_id": TARGET_CHANNEL_ID,
        "role_id": TARGET_ROLE_ID,
    }
    rule.update(overrides)
    return rule


def make_message_cog(*, forcehardcore, ignored=()):
    cog = object.__new__(message_module.Message)
    cog.bot = make_bot(
        db={
            "forcehardcore": forcehardcore,
            "hardcore": {str(SP_SERVER_ID): {"ignore": list(ignored)}},
        },
        stats={str(SP_SERVER_ID): {"enable": False}},
        langdetect=object(),
    )
    return cog


def test_legacy_channel_id_still_forces_everyone():
    msg = make_hardcore_message(role_ids=())

    assert message_module.forced_hardcore_applies(msg, [TARGET_CHANNEL_ID]) is True


def test_structured_rule_requires_matching_guild_channel_and_role():
    msg = make_hardcore_message(role_ids=[TARGET_ROLE_ID])

    assert message_module.forced_hardcore_applies(msg, [structured_rule()]) is True


@pytest.mark.parametrize(
    ("message_overrides", "rule_overrides"),
    [
        ({"guild_id": 1}, {}),
        ({"channel_id": 2}, {}),
        ({"role_ids": [3]}, {}),
        ({}, {"guild_id": 1}),
        ({}, {"channel_id": 2}),
        ({}, {"role_id": 3}),
    ],
)
def test_structured_rule_rejects_scope_mismatches(message_overrides, rule_overrides):
    message_options = {"role_ids": [TARGET_ROLE_ID], **message_overrides}
    msg = make_hardcore_message(**message_options)

    assert message_module.forced_hardcore_applies(
        msg, [structured_rule(**rule_overrides)]) is False


def test_malformed_rules_are_skipped_without_hiding_later_valid_rule():
    msg = make_hardcore_message(role_ids=[TARGET_ROLE_ID])
    rules = [
        None,
        "not-a-legacy-rule",
        {},
        {"channel_id": "invalid"},
        structured_rule(),
    ]

    assert message_module.forced_hardcore_applies(msg, rules) is True


def test_structured_rule_without_role_is_channel_wide():
    msg = make_hardcore_message(role_ids=())
    rule = structured_rule()
    rule.pop("role_id")

    assert message_module.forced_hardcore_applies(msg, [rule]) is True


@pytest.mark.asyncio
async def test_spanish_forced_rule_bypasses_ignore_list_and_asterisk(monkeypatch):
    msg = make_hardcore_message(
        role_ids=[TARGET_ROLE_ID],
        content="*This is a sufficiently long English message.",
        category_id=888,
    )
    cog = make_message_cog(
        forcehardcore=[structured_rule()],
        ignored=[TARGET_CHANNEL_ID, 888],
    )
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")

    assert await message_module.Message.lang_check(cog, msg) == ("en", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ignored", [(TARGET_CHANNEL_ID,), (888,)])
async def test_spanish_nightmare_hardcore_bypasses_ignored_channels_and_categories(
        monkeypatch, ignored):
    msg = make_hardcore_message(
        role_ids=[NIGHTMARE_HARDCORE_ROLE_ID],
        category_id=888,
    )
    cog = make_message_cog(forcehardcore=[], ignored=ignored)
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")

    assert await message_module.Message.lang_check(cog, msg) == ("en", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ignored", [(TARGET_CHANNEL_ID,), (888,)])
async def test_spanish_standard_hardcore_still_respects_ignored_channels_and_categories(
        monkeypatch, ignored):
    msg = make_hardcore_message(
        role_ids=[STANDARD_HARDCORE_ROLE_ID],
        category_id=888,
    )
    cog = make_message_cog(forcehardcore=[], ignored=ignored)
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")

    assert await message_module.Message.lang_check(cog, msg) == (None, False)


@pytest.mark.asyncio
async def test_spanish_hardcore_waits_for_onboarding_agreement(monkeypatch):
    msg = make_hardcore_message(role_ids=[STANDARD_HARDCORE_ROLE_ID])
    cog = make_message_cog(forcehardcore=[])
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")
    cog.bot.db["hardcore"][str(SP_SERVER_ID)]["agreement_pending"] = {str(msg.author.id): {}}

    assert await message_module.Message.lang_check(cog, msg) == (None, False)


@pytest.mark.asyncio
async def test_spanish_forced_rule_still_bypasses_missing_hardcore_config(monkeypatch):
    msg = make_hardcore_message(
        role_ids=[TARGET_ROLE_ID],
        content="*This is a sufficiently long English message.",
    )
    cog = make_message_cog(forcehardcore=[structured_rule()])
    cog.bot.db["hardcore"] = {}
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")

    assert await message_module.Message.lang_check(cog, msg) == ("en", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "msg",
    [
        make_hardcore_message(role_ids=()),
        make_hardcore_message(channel_id=123, role_ids=[TARGET_ROLE_ID]),
    ],
)
async def test_spanish_forced_rule_does_not_apply_without_full_scope(monkeypatch, msg):
    cog = make_message_cog(forcehardcore=[structured_rule()])
    monkeypatch.setattr(message_module.hf, "detect_language", lambda _: "en")

    assert await message_module.Message.lang_check(cog, msg) == (None, False)


@pytest.mark.asyncio
async def test_chinese_legacy_forcehardcore_still_bypasses_normal_role():
    msg = make_hardcore_message(
        guild_id=cnserver_module.CH_SERVER_ID,
        channel_id=123,
        content="test message",
    )
    cog = object.__new__(cnserver_module.Cnserver)
    cog.bot = make_bot(db={"forcehardcore": [123], "hardcore": {}})
    cog.cn_lang_check = AsyncMock()

    await cnserver_module.Cnserver.on_message(cog, msg)

    cog.cn_lang_check.assert_awaited_once_with(msg, check_hardcore_role=False)


@pytest.mark.asyncio
async def test_missing_chinese_hardcore_config_does_not_erase_forced_rules():
    rule = structured_rule()
    msg = make_hardcore_message(
        guild_id=cnserver_module.CH_SERVER_ID,
        channel_id=456,
        content="test message",
    )
    cog = object.__new__(cnserver_module.Cnserver)
    cog.bot = make_bot(db={"forcehardcore": [rule], "hardcore": {}})
    cog.cn_lang_check = AsyncMock()

    await cnserver_module.Cnserver.on_message(cog, msg)

    assert cog.bot.db["forcehardcore"] == [rule]
    cog.cn_lang_check.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("learning_role_id", "detected_lang", "content"),
    [
        (297415063302832128, "en", "This is English"),
        (247021017740869632, "es", "Este texto es español"),
    ],
)
async def test_spanish_hardcore_deletes_the_non_target_language(
        learning_role_id, detected_lang, content):
    roles = {
        role_id: make_role(role_id=role_id)
        for role_id in (
            247021017740869632,
            297415063302832128,
            243853718758359040,
            247020385730691073,
        )
    }
    guild = make_guild(roles=roles.values())
    author = make_member(guild=guild, roles=[roles[learning_role_id]])
    msg = make_message(
        hardcore=True,
        guild=guild,
        author=author,
        detected_lang=detected_lang,
        content=content,
    )
    cog = object.__new__(message_module.Message)

    await message_module.Message.spanish_server_hardcore.__wrapped__(cog, msg)

    msg.delete.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prediction, content, mode, outcome",
    [
        ("es", "Este mensaje está escrito en español.", "personal", "kept"),
        (None, "An ambiguous test message.", "forced", "abstained"),
        ("en", "This is a message with holi.", "personal", "exempt"),
        ("en", "This is a long English sentence. https://example.com", "forced", "deleted"),
        ("en", "This message was already deleted.", "forced", "delete_raced"),
        ("en", "This message could not be deleted.", "forced", "delete_failed"),
        ("en", "Short text", "forced", None),
        ("en", 'This message is in an excluded channel.', "forced", None),
    ],
)
async def test_spanish_hardcore_audit_through_message_listener(
    monkeypatch, tmp_path, prediction, content, mode, outcome,
):
    channel_id = (
        next(iter(message_module.DELETE_LOG_EXCLUDED_CHANNEL_IDS))
        if outcome is None and len(content) > 15 else TARGET_CHANNEL_ID
    )
    raw = make_hardcore_message(
        channel_id=channel_id,
        role_ids=[STANDARD_HARDCORE_ROLE_ID, 297415063302832128],
        content=content,
    )
    raw.author = Mock(spec=discord.Member, roles=raw.author.roles, id=42, bot=False)
    raw.webhook_id = None
    raw.id = 1234
    raw.type = discord.MessageType.default
    raw.delete = AsyncMock()
    raw._state = types.SimpleNamespace(http=types.SimpleNamespace(delete_message=raw.delete))
    http_response = Mock(status=404, reason="Not Found")
    if outcome == "delete_raced":
        raw.delete.side_effect = discord.NotFound(http_response, "gone")
    if outcome == "delete_failed":
        raw.delete.side_effect = discord.Forbidden(Mock(status=403, reason="Forbidden"), "denied")

    cog = make_message_cog(forcehardcore=[channel_id] if mode == "forced" else [])
    cog.bot.owner_id = 43
    cog.bot.langdetect = types.SimpleNamespace(rai_corpus_identity=f"corpus-{mode}")
    async def run_hardcore(cog, msg):
        task = await message_module.Message.spanish_server_hardcore(cog, msg)
        await task

    cog.all_tasks = {run_hardcore}
    monkeypatch.setattr(message_module.utils, "asyncio_task_done_callback", lambda _: None)
    audit = message_module.HardcoreAudit(tmp_path / "private" / "audit.sqlite")
    cog.hardcore_audit = audit
    detector = Mock(return_value=prediction)
    monkeypatch.setattr(message_module.hf, "detect_language", detector)
    notify = AsyncMock()
    monkeypatch.setattr(message_module, "notify_hardcore_deletion", notify)

    if outcome == "delete_failed":
        with pytest.raises(discord.Forbidden):
            await cog.on_message(raw)
    else:
        await cog.on_message(raw)

    expected_delete = outcome in {"deleted", "delete_raced", "delete_failed"} or (
        channel_id != TARGET_CHANNEL_ID
    )
    assert raw.delete.await_count == int(expected_delete)
    assert notify.await_count == int(outcome == "deleted" or channel_id != TARGET_CHANNEL_ID)
    if outcome == "deleted":
        assert notify.await_args.args[0].id == raw.id
        assert notify.await_args.kwargs == {"forced": mode == "forced", "required_lang": "es"}
    counts = list(audit.read("summary"))
    deletions = list(audit.read("deletions"))
    if outcome is None:
        assert not counts and not deletions
        if channel_id == TARGET_CHANNEL_ID:
            detector.assert_not_called()
        return

    assert len(counts) == 1
    row = counts[0]
    assert (row["version"], row["target"], row["mode"], row["corpus"], row["outcome"], row["count"]) == (
        "v1.0.0", "es", mode, f"corpus-{mode}", outcome, 1,
    )
    if outcome == "deleted":
        assert len(deletions) == 1
        deletion = deletions[0]
        assert deletion["message_id"] == raw.id
        assert deletion["author_id"] == raw.author.id
        assert deletion["channel_id"] == raw.channel.id
        assert deletion["detected_language"] == prediction
        assert deletion["original_text"] == content
        assert deletion["classifier_input"] == detector.call_args.args[0]
        assert deletion["classifier_input"] != content
        audit.expire(datetime.now(timezone.utc) + timedelta(days=91))
        assert not list(audit.read("deletions"))
        assert list(audit.read("summary")) == counts
        assert audit.path.stat().st_mode & 0o077 == 0
    else:
        assert not deletions


def test_audit_adds_author_columns_to_existing_database(tmp_path):
    path = tmp_path / "private" / "audit.sqlite"
    path.parent.mkdir(mode=0o700)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE deletions (
            message_id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, version TEXT NOT NULL,
            target TEXT NOT NULL, mode TEXT NOT NULL, corpus TEXT NOT NULL,
            detected_language TEXT NOT NULL, original_text TEXT NOT NULL, classifier_input TEXT NOT NULL)""")
        db.execute("INSERT INTO deletions VALUES (1, '2026-12-19T00:00:00+00:00', 'v1.0.0', 'en', "
                   "'forced', 'c', 'es', 'old', 'old')")
    path.chmod(0o600)
    audit = message_module.HardcoreAudit(path)
    audit.record(message_module.HardcoreEvaluation("forced", "new", "new", "c", author_id=7, channel_id=9),
                 "en", "deleted", deletion=(2, "es"))
    rows = {row["message_id"]: row for row in audit.read("deletions")}
    assert (rows[1]["author_id"], rows[1]["channel_id"]) == (0, 0)
    assert (rows[2]["author_id"], rows[2]["channel_id"]) == (7, 9)


@pytest.mark.asyncio
@pytest.mark.parametrize("forced", [True, False])
async def test_hardcore_dm_explains_forced_channel_or_role(forced):
    msg = Mock()
    msg.channel.mention = "<#123>"
    msg.content = "x" * 3000
    msg.author.send = AsyncMock()

    await message_module.notify_hardcore_deletion(msg, forced=forced, required_lang="en")

    sent = msg.author.send.await_args.args[0]
    assert len(sent) <= 2000
    if forced:
        assert "Your messages in <#123> must be in English." in sent
        assert "Tus mensajes en <#123> deben estar en inglés." in sent
        assert "hardcore" not in sent.lower()
        assert "`;hc`" not in sent
    else:
        assert "Because you have the Hardcore role, I deleted your message in <#123>." in sent
        assert "Como tienes el rol de Hardcore, borré tu mensaje en <#123>." in sent
        assert "You must write in English." in sent
        assert "Debes escribir en inglés." in sent
        assert sent.count("`;hc`") == 2
