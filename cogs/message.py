import asyncio
import importlib
import logging
import re
import sqlite3
import string
import time
import traceback
import urllib
from datetime import timedelta, datetime, timezone
from functools import wraps
from typing import TYPE_CHECKING, Optional, Callable
from urllib.error import HTTPError

import discord
from discord.ext import commands, tasks
from emoji import is_emoji
from lingua import Language, LanguageDetectorBuilder

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
from Levenshtein import distance as LDist
import requests
from socket import gaierror

from cogs.utils.BotUtils import bot_utils as utils
from .utils import helper_functions as hf
from .utils import ciri
from .utils.hardcore import SP_HARDCORE_ROLE_IDS, SP_NIGHTMARE_HARDCORE_ROLE_ID
from .utils.hardcore_attribution import session_corpus
from .utils import hardcore_audit as _hardcore_audit_module
# Extension reloads leave support modules cached; refresh this one so the cog and its
# audit classes always come from the same revision.
importlib.reload(_hardcore_audit_module)
from .utils.hardcore_audit import (
    AUDIT_PATH, DELETE_LOG_EXCLUDED_CHANNEL_IDS, HardcoreAudit, HardcoreEvaluation,
)

if TYPE_CHECKING:
    from Rai import Rai
    from .logger import Logger

MODCHAT_SERVER_ID = 257984339025985546
RYRY_SPAM_CHAN = 275879535977955330
JP_SERVER_ID = 189571157446492161
SP_SERVER_ID = 243838819743432704
CH_SERVER_ID = 266695661670367232
CL_SERVER_ID = 320439136236601344
RY_SERVER_ID = 275146036178059265
MODBOT_ID = 713245294657273856

ENG_ROLE = {
    266695661670367232: 266778623631949826,  # C-E Learning English Role
    320439136236601344: 474825178204078081  # r/CL Learning English Role
}
RYRY_RAI_BOT_ID = 270366726737231884

ANTISPAM_EXEMPT_ROLE_ID = 591745589054668817
SP_TRIAL_ROLE_ID = ANTISPAM_EXEMPT_ROLE_ID
SP_SERVER_STAFF_ROLE_ID = 258819531193974784
SP_INCIDENTS_CHANNEL_ID = 808077477703712788
ANTISPAM_REVIEW_TIMEOUT_SECONDS = 60 * 60
ANTISPAM_TIMEOUT_MATCH_TOLERANCE_SECONDS = 5
MAX_LANGUAGE_LINKS_PER_DAY = 25
GOOGLE_TRANSLATE_ENDPOINT = "https://clients5.google.com/translate_a/t"
GOOGLE_TRANSLATE_BLANK_RETRY_DELAY = 0.5
on_message_functions = []


def _google_translation_row(text: str, target: str) -> list:
    """Fetch the result row from Google's compact JSON endpoint.

    deep-translator scrapes the mobile HTML page, which can return an HTTP 200
    response containing Google's Error 500 page. The scraper mistakes that page
    for translated text, so use the JSON response consumed by Google's Chrome
    extension and validate its shape before returning anything.
    """
    response = requests.get(
        GOOGLE_TRANSLATE_ENDPOINT,
        params={
            "client": "dict-chrome-ex",
            "sl": "auto",
            "tl": target,
            "q": text,
        },
        timeout=10,
    )
    response.raise_for_status()

    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError("Google Translate returned an invalid response") from exc

    if (
        not isinstance(payload, list)
        or not payload
        or not isinstance(payload[0], list)
        or not payload[0]
        or not isinstance(payload[0][0], str)
    ):
        raise ValueError("Google Translate returned an invalid response")
    return payload[0]


def translate_text(text: str, target: str) -> str:
    row = _google_translation_row(text, target)
    retried = not row[0].strip()
    if retried:
        # This synchronous function runs in a worker. Retry only the blank target.
        time.sleep(GOOGLE_TRANSLATE_BLANK_RETRY_DELAY)
        try:
            row = _google_translation_row(text, target)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Google translation retry target=%s outcome=error exception=%s",
                target, type(exc).__name__,
            )
            raise
    translated = row[0].strip()
    if not translated:
        logging.getLogger(__name__).warning("Google translation retry target=%s outcome=blank", target)
        source = row[1] if len(row) > 1 else None
        if not isinstance(source, str) or not re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z]{2,8})?", source):
            source = "unknown"
        error = ValueError("Google Translate returned an empty response")
        error.add_note(
            f"Both attempts returned a blank translation. Target={target}, "
            f"detected source={source}, input characters={len(text)}."
        )
        raise error

    normalized = translated.casefold().replace("’", "'")
    if (
        "error 500" in normalized
        and "please try again later" in normalized
        and "that's all we know" in normalized
    ):
        if retried:
            logging.getLogger(__name__).warning("Google translation retry target=%s outcome=error_page", target)
        raise ValueError("Google Translate returned an error page")

    if retried:
        logging.getLogger(__name__).warning("Google translation retry target=%s outcome=recovered", target)
    return translated


HARDCORE_LANGUAGE_NAMES = {"en": ("English", "inglés"), "es": ("Spanish", "español")}


def hardcore_deletion_notification(channel_mention: str, required_lang: str, forced: bool) -> str:
    """Bilingual explanation of why Spanish-server hardcore deleted a message."""
    english, spanish = HARDCORE_LANGUAGE_NAMES[required_lang]
    if forced:
        return (
            f"Hardcore deleted a long message in {channel_mention}. That channel has forced hardcore: "
            f"messages must be in {english}, whether or not you have the Hardcore role, "
            f"so `;hc` won't change this.\n"
            f"Hardcore borró un mensaje largo en {channel_mention}. Ese canal tiene Hardcore forzado: "
            f"los mensajes deben estar en {spanish}, tengas o no el rol de Hardcore, "
            f"así que `;hc` no cambia esto."
        )
    return (
        f"Hardcore deleted a long message in {channel_mention} because you have the Hardcore role "
        f"and it was not in {english}. You can remove the role with `;hc`.\n"
        f"Hardcore borró un mensaje largo en {channel_mention} porque tienes el rol de Hardcore "
        f"y no estaba en {spanish}. Puedes quitarte el rol con `;hc`."
    )


async def notify_hardcore_deletion(msg: discord.Message, *, forced: bool, required_lang: str):
    """DM the author their deleted message along with why Hardcore removed it."""
    notification = hardcore_deletion_notification(msg.channel.mention, required_lang, forced)
    # Discord DMs are capped at 2000 characters, including the notification and code fence.
    content = msg.content[:2000 - len(notification) - len("\n```\n```")]
    try:
        await msg.author.send(f"{notification}\n```{content}```")
    except discord.Forbidden:
        return


def forced_hardcore_applies(msg: discord.Message, config: object) -> bool:
    """Return whether a legacy or role-scoped forced-hardcore rule matches a message.

    Legacy integer entries continue to force hardcore for everyone in a channel.
    Dictionary entries may additionally scope the channel to a guild and role:
    {"guild_id": 123, "channel_id": 456, "role_id": 789}.
    """
    if not isinstance(config, list) or not msg.guild:
        return False

    channel_id = msg.channel.id
    author_role_ids = {role.id for role in getattr(msg.author, 'roles', [])}

    for rule in config:
        if isinstance(rule, int):
            if rule == channel_id:
                return True
            continue

        if not isinstance(rule, dict):
            continue

        try:
            rule_channel_id = int(rule['channel_id'])
            rule_guild_id = int(rule.get('guild_id', msg.guild.id))
            role_id = rule.get('role_id')
            rule_role_id = int(role_id) if role_id is not None else None
        except (KeyError, TypeError, ValueError):
            continue

        if rule_channel_id != channel_id or rule_guild_id != msg.guild.id:
            continue
        if rule_role_id is None or rule_role_id in author_role_ids:
            return True

    return False


def should_execute_task(allow_bots, allow_self, allow_message_types, self, msg):
    """
    Determines if the task should execute based on message properties.
    """
    # if not allow_dms and msg.channel.type == discord.ChannelType.private:
    #     return False
    if not allow_bots and msg.author.bot:
        return False
    if not allow_self and msg.author.id == self.bot.user.id:
        return False
    if msg.type not in (allow_message_types or []) + [discord.MessageType.default, discord.MessageType.reply]:
        return False
    return True


def on_message_function(allow_bots: bool = False,
                        allow_self: bool = False,
                        allow_message_types: Optional[list[discord.MessageType]] = None,
                        time_threshold: float = 5.,
                        expected_sleep: float = 0.) -> Callable:
    def decorator(func: Callable):
        # wrapper just to turn function into an asyncio task coroutine
        @wraps(func)  # Ensures the function retains its original name and docstring
        # needs to be async to work with asyncio.gather()
        async def wrapper(*args, **kwargs):
            if not should_execute_task(allow_bots, allow_self, allow_message_types, *args):
                return lambda *a, **kw: None  # No-op lambda for skipped tasks

            # time_task() is a wrapper that returns an uncalled async function definition
            # this is what asyncio_task needs, you're supposed to give it a function to call later
            task = utils.asyncio_task(
                time_task(func, *args, time_threshold=time_threshold, expected_sleep=expected_sleep),
                                      task_name=f"on_message.{func.__name__}")
            return task

        # Replace `func` with `wrapper` in the registered functions
        if wrapper.__name__ not in [f['func'].__name__ for f in on_message_functions]:
            on_message_functions.append({
                'func': wrapper,  # Use the wrapper instead of the original function
                'allow_bots': allow_bots,
                'allow_self': allow_self,
            })

        return wrapper

    return decorator


def log_time(t_in, description: str):
    new_time = time.perf_counter()
    diff = new_time - t_in
    print(f"Elapsed time: {diff:.2f} seconds ({description})")
    return new_time


def time_task(func, *args, time_threshold: float = 0.5, expected_sleep: float = 0.):
    @wraps(func)
    async def time_task_internal():
        t1 = time.perf_counter()
        result = await func(*args)
        t2 = time.perf_counter()
        diff = t2 - t1
        adjusted_diff = diff - expected_sleep
        if adjusted_diff > time_threshold:
            if expected_sleep > 0:
                print(
                    f"on_message function {func.__name__} took {diff:.2f} seconds to run "
                    f"({adjusted_diff:.2f}s excluding expected {expected_sleep:.2f}s wait).")
            else:
                print(
                    f"on_message function {func.__name__} took {diff:.2f} seconds to run.")
        return result

    return time_task_internal


def sanitize_scam_content(content: str) -> str:
    content = re.sub(r"([\w-]+)\.com", "URL_REMOVED.com", content)
    content = re.sub(r"\[([\w/:.\-]+)]\([\w/:.\-]* ?\)", r"[\1](URL_REMOVED)", content)
    return content


def extract_scam_message_and_rule(content: str) -> tuple[str, str]:
    rule_match = re.search("Rule:\\s*([^\\u2022\\n]+)", content)
    rule = rule_match.group(1).strip() if rule_match else "Unknown AutoMod rule"

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    keyword_line_index = next((i for i, line in enumerate(lines) if "Keyword:" in line), None)

    if keyword_line_index is not None and keyword_line_index > 0:
        message_text = lines[keyword_line_index - 1]
    elif len(lines) >= 2:
        message_text = lines[1]
    else:
        message_text = content.strip()

    return message_text, rule


def extract_automod_keyword(content: str) -> str:
    keyword_match = re.search("Keyword:\\s*([^\\u2022\\n]+)", content)
    if not keyword_match:
        return ""

    return keyword_match.group(1).strip().strip("*")


def parse_automod_timeout_duration(message: discord.Message) -> timedelta:
    if not message.embeds:
        return timedelta(0)
    
    embed = message.embeds[0]
    if not embed.fields:
        return timedelta(0)
    
    timeout_duration_seconds = 0
    for field in embed.fields:
        if field.name == 'timeout_duration':
            timeout_duration_seconds = int(field.value)
    
    return timedelta(seconds=timeout_duration_seconds)


SCAM_APPEAL_INSTRUCTIONS = \
"""**You've been banned from the Spanish-English Language Exchange.**

If your account was hacked, please do the following steps before appealing your ban:
1. Change your password.
2. Enable two-factor authentication: <https://support.discord.com/hc/en-us/articles/219576828-Setting-up-Multi-Factor-Authentication>
3. Remove all applications from your profile: <https://www.iorad.com/player/2100432/Discord---How-to-deauthorize-an-app->

Si tu cuenta ha sido hackeada, por favor sigue los siguientes pasos antes de apelar tu baneo:
1. Cambia tu contraseña.
2. Activa la autenticación de dos factores: <https://support.discord.com/hc/es/articles/219576828-Configurando-la-Autenticación-de-múltiples-factores>
3. Elimina todas las aplicaciones de tu perfil: <https://www.iorad.com/player/2100432/Discord---How-to-deauthorize-an-app->

**__ Appeal link: https://discord.gg/pnHEGPah8X __**"""

BAN_APPEAL_LINK = "https://discord.gg/pnHEGPah8X"


def incident_ban_dm_embed(guild: discord.Guild, reason: str) -> discord.Embed:
    embed = discord.Embed(
        title=f"You're being banned from {guild.name}",
        color=discord.Color.blue(),
    )
    embed.add_field(name="Reason", value=reason, inline=False)
    embed.add_field(name="Appeal", value=BAN_APPEAL_LINK, inline=False)
    return embed


def scam_ban_reason(content: str) -> str:
    sanitized_content = sanitize_scam_content(content)
    return f"Automatic ban: Hacked account. ({sanitized_content[:150]}...)"


class ScamBanPromptView(utils.RaiView):
    def __init__(self,
                 bot: "Rai",
                 target: discord.Member,
                 content: str):
        super().__init__(timeout=24 * 60 * 60)
        self.bot = bot
        self.target = target
        self.content = content
        self.message: Optional[discord.Message] = None
        self.ban_in_progress = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if hf.trial_helper_check(interaction):
            return True

        await interaction.response.send_message(
            "Only Spanish server trial staff or above can use this button.",
            ephemeral=True
        )
        return False

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True

        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Ban User", style=discord.ButtonStyle.danger)
    async def ban_user(self, interaction: discord.Interaction, _: discord.ui.Button):
        await interaction.response.send_modal(ScamBanReasonModal(self))

    async def submit_ban(self, interaction: discord.Interaction, reason: str, silent: bool) -> None:
        if not hf.trial_helper_check(interaction):
            await interaction.response.send_message(
                "Only Spanish server trial staff or above can use this button.",
                ephemeral=True,
            )
            return

        if self.ban_in_progress or self.is_finished():
            await interaction.response.send_message(
                "This incident is already being handled.",
                ephemeral=True,
            )
            return

        self.ban_in_progress = True
        await interaction.response.defer()

        actual_silent = silent
        dm_sent = False
        if silent:
            notification_status = "Silent (no DM sent)"
        else:
            try:
                await self.target.send(embed=incident_ban_dm_embed(interaction.guild, reason))
                dm_sent = True
                actual_silent = False
                notification_status = "DM sent with the reason and appeal link"
            except (discord.Forbidden, discord.HTTPException):
                actual_silent = True
                notification_status = "DM could not be delivered; ban completed silently"

        try:
            await interaction.guild.ban(self.target, reason=reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            self.ban_in_progress = False
            dm_notice = " The user was already sent the ban notification." if dm_sent else ""
            await interaction.followup.send(
                f"I couldn't ban {self.target.mention}: `{e}`{dm_notice}",
                ephemeral=True
            )
            return

        hf.add_to_modlog(None, [self.target, interaction.guild], 'Ban', reason, actual_silent, None,
                         jump_url=self.message.jump_url if self.message else None)

        for item in self.children:
            item.disabled = True

        self.stop()
        result_content = (
            f"Banned {self.target.mention}.\n"
            f"Reason: {discord.utils.escape_mentions(reason)}\n"
            f"Notification: {notification_status}\n"
            f"-# Incident handled by {interaction.user.mention}"
        )
        if self.message:
            await self.message.edit(content=result_content, view=self)
        else:
            await interaction.edit_original_response(content=result_content, view=self)

    @discord.ui.button(label="False Alarm", style=discord.ButtonStyle.secondary)
    async def false_alarm(self, interaction: discord.Interaction, _: discord.ui.Button):
        if self.ban_in_progress or self.is_finished():
            await interaction.response.send_message(
                "This incident is already being handled.",
                ephemeral=True,
            )
            return

        self.ban_in_progress = True
        try:
            await interaction.response.defer()
        except Exception:
            self.ban_in_progress = False
            raise

        try:
            await self.target.edit(
                timed_out_until=None,
                reason="False alarm on AutoMod scam timeout"
            )
        except (discord.Forbidden, discord.HTTPException) as e:
            self.ban_in_progress = False
            await interaction.followup.send(
                f"I couldn't remove the timeout from {self.target.mention}: `{e}`",
                ephemeral=True
            )
            return

        guild_modlog = self.bot.db['modlog'].setdefault(str(interaction.guild.id), {'channel': None})
        user_modlog = guild_modlog.setdefault(str(self.target.id), [])
        for i in range(len(user_modlog) - 1, -1, -1):
            entry = user_modlog[i]
            if entry['type'] != 'AutoMod Timeout':
                continue
            # self.content is the reported message content
            # entry['reason'] is the stored content in the database
            # however, the stored content has the automod keyword bolded like **keyword**
            if self.content in re.sub(r'\*\*(.*?)\*\*', r'\1', entry['reason']):
                del user_modlog[i]
                break

        for item in self.children:
            item.disabled = True

        self.stop()
        await interaction.edit_original_response(
            content=f"Marked as false alarm. I've removed the timeout from {self.target.mention} "
                    f"and deleted that modlog entry.\n"
                    f"-# Incident handled by {interaction.user.mention}",
            view=self
        )


class ScamBanReasonModal(utils.RaiModal, title="Ban User"):
    def __init__(self, prompt_view: ScamBanPromptView):
        super().__init__(timeout=5 * 60)
        self.prompt_view = prompt_view
        self.reason = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            placeholder="Why should this user be banned?",
            default="Hacked account",
            required=True,
            min_length=3,
            max_length=400,
        )
        self.notification = discord.ui.RadioGroup(
            required=True,
            options=[
                discord.RadioGroupOption(
                    label="Send DM",
                    value="dm",
                    description="Send the reason and appeal link before banning.",
                ),
                discord.RadioGroupOption(
                    label="Silent",
                    value="silent",
                    description="Ban without sending the user a DM.",
                ),
            ],
        )
        self.add_item(discord.ui.Label(
            text="Ban reason",
            description="Saved to the modlog and shown to the user unless the ban is silent.",
            component=self.reason,
        ))
        self.add_item(discord.ui.Label(
            text="Notification",
            description="Choose whether Rai should contact the user before banning.",
            component=self.notification,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        reason = self.reason.value.strip()
        if not reason:
            await interaction.response.send_message(
                "Please enter a ban reason.",
                ephemeral=True,
            )
            return

        await self.prompt_view.submit_ban(
            interaction,
            reason,
            silent=self.notification.value == "silent",
        )


def spanish_antispam_staff_check(ctx: commands.Context | discord.Interaction) -> bool:
    """Allow Spanish Trial, Server Staff, and existing higher moderation tiers."""
    guild = getattr(ctx, 'guild', None)
    if not guild or guild.id != SP_SERVER_ID:
        return False

    author = getattr(ctx, 'user', None) or getattr(ctx, 'author', None)
    author_role_ids = {role.id for role in getattr(author, 'roles', [])}
    if author_role_ids.intersection({SP_TRIAL_ROLE_ID, SP_SERVER_STAFF_ROLE_ID}):
        return True

    return bool(hf.trial_helper_check(ctx))


def antispam_review_claims(bot: "Rai") -> dict[tuple[int, int], object]:
    """Return the in-memory claims that prevent duplicate antispam incidents."""
    claims = getattr(bot, 'antispam_review_claims', None)
    if not isinstance(claims, dict):
        claims = {}
        bot.antispam_review_claims = claims
    return claims


def release_antispam_claim(bot: "Rai",
                           claim_key: tuple[int, int],
                           claim_token: object) -> None:
    claims = antispam_review_claims(bot)
    if claims.get(claim_key) is claim_token:
        del claims[claim_key]


def schedule_antispam_claim_release(bot: "Rai",
                                    claim_key: tuple[int, int],
                                    claim_token: object,
                                    release_at: datetime) -> None:
    delay = max((release_at - discord.utils.utcnow()).total_seconds(), 0)
    asyncio.get_running_loop().call_later(
        delay,
        release_antispam_claim,
        bot,
        claim_key,
        claim_token,
    )


def antispam_timeout_matches(current: Optional[datetime], expected: datetime) -> bool:
    if current is None:
        return False
    return abs((current - expected).total_seconds()) <= ANTISPAM_TIMEOUT_MATCH_TOLERANCE_SECONDS


async def current_antispam_member(guild: discord.Guild,
                                  target: discord.Member) -> Optional[discord.Member]:
    """Fetch fresh timeout state so review buttons cannot undo a newer sanction."""
    try:
        return await guild.fetch_member(target.id)
    except Exception:
        return None


async def clear_matching_antispam_timeout(guild: discord.Guild,
                                          target: discord.Member,
                                          expected_timeout: datetime,
                                          reason: str) -> tuple[bool, str]:
    member = await current_antispam_member(guild, target)
    if member is None:
        return False, "I couldn't verify the user's current timeout, so I left it unchanged."

    current_timeout = getattr(member, 'timed_out_until', None)
    if current_timeout is None:
        return True, "The antispam timeout had already expired."
    if not antispam_timeout_matches(current_timeout, expected_timeout):
        return False, (
            "The user's timeout has changed since this alert, so I did not remove the newer sanction."
        )

    try:
        await member.edit(timed_out_until=None, reason=reason)
    except Exception as exc:
        return False, f"I couldn't remove the antispam timeout: `{exc}`"
    return True, "Removed the antispam timeout."


class AntispamReviewView(utils.RaiView):
    """Let Spanish moderation staff confirm or undo a general antispam mute."""

    def __init__(self,
                 bot: "Rai",
                 target: discord.Member,
                 reason: str,
                 incident_id: str,
                 expected_timeout: datetime,
                 claim_key: tuple[int, int],
                 claim_token: object):
        super().__init__(timeout=ANTISPAM_REVIEW_TIMEOUT_SECONDS)
        self.bot = bot
        self.target = target
        self.reason = reason
        self.incident_id = incident_id
        self.expected_timeout = expected_timeout
        self.claim_key = claim_key
        self.claim_token = claim_token
        self.message: Optional[discord.Message] = None
        self.action_in_progress = False

    def disable_items(self) -> None:
        for item in self.children:
            item.disabled = True

    def release_claim(self) -> None:
        release_antispam_claim(self.bot, self.claim_key, self.claim_token)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if spanish_antispam_staff_check(interaction):
            return True
        await interaction.response.send_message(
            "Only Spanish server Trial or Server Staff and above can handle this incident.",
            ephemeral=True,
        )
        return False

    async def reject_unavailable_action(self, interaction: discord.Interaction) -> bool:
        if not spanish_antispam_staff_check(interaction):
            await interaction.response.send_message(
                "Only Spanish server Trial or Server Staff and above can handle this incident.",
                ephemeral=True,
            )
            return True
        if self.action_in_progress or self.is_finished():
            await interaction.response.send_message(
                "This antispam incident is already being handled.",
                ephemeral=True,
            )
            return True
        return False

    async def on_timeout(self) -> None:
        self.action_in_progress = True
        self.disable_items()
        self.release_claim()
        if self.message:
            try:
                await self.message.edit(
                    content=(f"Antispam review expired for {self.target.mention}; "
                             "Rai made no automatic change to the user's current timeout."),
                    view=self,
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        self.stop()

    @discord.ui.button(label="Ban User", style=discord.ButtonStyle.danger)
    async def ban_user(self, interaction: discord.Interaction, _: discord.ui.Button):
        if await self.reject_unavailable_action(interaction):
            return
        await interaction.response.send_modal(AntispamBanReasonModal(self))

    async def submit_ban(self, interaction: discord.Interaction, reason: str, silent: bool,
                         *, as_hacked: bool = False) -> None:
        if await self.reject_unavailable_action(interaction):
            return

        self.action_in_progress = True
        await interaction.response.defer()

        if as_hacked:
            reason = hf.HACKED_ACCOUNT_BAN_REASON
            silent = False
        actual_silent = silent
        dm_sent = False
        if silent:
            notification_status = "Silent (no DM sent)"
        else:
            try:
                dm_embed = (hf.hacked_account_ban_embed(interaction.guild) if as_hacked
                            else incident_ban_dm_embed(interaction.guild, reason))
                await self.target.send(embed=dm_embed)
                dm_sent = True
                actual_silent = False
                notification_status = "DM sent with the reason and appeal link"
            except (discord.Forbidden, discord.HTTPException):
                actual_silent = True
                notification_status = "DM could not be delivered; ban completed silently"

        timeout_warning = ""
        try:
            if as_hacked:
                _, timeout_warning = await hf.ban_hacked_account(interaction.guild, self.target, interaction.user)
            else:
                await interaction.guild.ban(self.target, reason=reason)
        except discord.HTTPException as exc:
            self.action_in_progress = False
            dm_notice = " The user was already sent the ban notification." if dm_sent else ""
            await interaction.followup.send(
                f"I couldn't ban {self.target.mention}: `{exc}`{dm_notice}",
                ephemeral=True,
            )
            return

        modlog_warning = ""
        try:
            modlog_result = hf.add_to_modlog(
                None,
                [self.target, interaction.guild],
                'Ban',
                reason,
                actual_silent,
                None,
                incident_id=self.incident_id,
                jump_url=self.message.jump_url if self.message else None,
            )
            if modlog_result is None:
                modlog_warning = "Warning: the ban succeeded, but no modlog configuration was available.\n"
        except Exception as exc:
            modlog_warning = f"Warning: the ban succeeded, but its modlog entry failed: `{exc}`\n"

        self.disable_items()
        self.stop()
        self.release_claim()

        if timeout_warning:
            timeout_warning += "\n"
        result_content = (
            f"Banned {self.target.mention} after the antispam alert.\n"
            f"Reason: {discord.utils.escape_mentions(reason)}\n"
            f"Notification: {notification_status}\n"
            f"{timeout_warning}"
            f"{modlog_warning}"
            f"-# Incident handled by {interaction.user.mention}"
        )
        try:
            if self.message:
                await self.message.edit(content=result_content, view=self)
            else:
                await interaction.edit_original_response(content=result_content, view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    @discord.ui.button(label="False Alarm", style=discord.ButtonStyle.secondary)
    async def false_alarm(self, interaction: discord.Interaction, _: discord.ui.Button):
        if await self.reject_unavailable_action(interaction):
            return

        self.action_in_progress = True
        await interaction.response.defer()
        cleared, timeout_status = await clear_matching_antispam_timeout(
            interaction.guild,
            self.target,
            self.expected_timeout,
            reason=f"Antispam false alarm handled by {interaction.user} ({interaction.user.id})",
        )
        if not cleared:
            self.action_in_progress = False
            await interaction.followup.send(
                timeout_status,
                ephemeral=True,
            )
            return

        guild_modlog = self.bot.db.get('modlog', {}).get(str(interaction.guild.id), {})
        user_modlog = guild_modlog.get(str(self.target.id), [])
        removed_modlog = False
        for index, entry in enumerate(user_modlog):
            if (entry.get('type') == 'Mute'
                    and entry.get('antispam_incident_id') == self.incident_id):
                del user_modlog[index]
                removed_modlog = True
                break

        self.disable_items()
        self.stop()
        self.release_claim()
        log_status = (
            "Deleted its exact mute modlog entry."
            if removed_modlog
            else "Its tagged mute modlog entry was already absent."
        )
        result_content = (
            f"Marked as a false alarm for {self.target.mention}. {timeout_status} "
            f"{log_status}\n"
            f"-# Incident handled by {interaction.user.mention}"
        )
        try:
            if self.message:
                await self.message.edit(content=result_content, view=self)
            else:
                await interaction.edit_original_response(content=result_content, view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


class AntispamBanReasonModal(utils.RaiModal, title="Ban User"):
    def __init__(self, prompt_view: AntispamReviewView):
        super().__init__(timeout=5 * 60)
        self.prompt_view = prompt_view
        self.reason = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            placeholder="Why should this user be banned?",
            default=prompt_view.reason[:400],
            required=False,
            min_length=3,
            max_length=400,
        )
        self.ban_type = discord.ui.RadioGroup(
            required=True,
            options=[
                discord.RadioGroupOption(
                    label="Ban Silent",
                    value="silent",
                    description="Ban without sending the user a DM.",
                ),
                discord.RadioGroupOption(
                    label="Ban",
                    value="dm",
                    description="Send the reason and appeal link before banning.",
                ),
                discord.RadioGroupOption(
                    label="Ban as hacked",
                    value="hacked",
                    description="Send account recovery instructions and delete the last 24 hours of messages.",
                ),
            ],
        )
        self.add_item(discord.ui.Label(
            text="Ban reason",
            description="Required for Ban and Ban Silent. Ban as hacked uses the preset reason.",
            component=self.reason,
        ))
        self.add_item(discord.ui.Label(
            text="Ban type",
            component=self.ban_type,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ban_type = self.ban_type.value
        reason = self.reason.value.strip()
        if ban_type != "hacked" and len(reason) < 3:
            await interaction.response.send_message(
                "Please enter a ban reason.",
                ephemeral=True,
            )
            return
        await self.prompt_view.submit_ban(
            interaction,
            reason,
            silent=ban_type == "silent",
            as_hacked=ban_type == "hacked",
        )


async def handle_scam_timeout_followup(bot: "Rai", msg: hf.RaiMessage, content: str,
                                       timeout_duration: timedelta) -> None:
    if timeout_duration <= timedelta(minutes=5):
        return

    prompt_text = (
        "Shall I ban the above user?\n"
        "-# Open the ban form to enter a reason and choose whether to notify the user."
    )
    view = ScamBanPromptView(bot, msg.author, content)
    prompt_msg = await msg.reply(prompt_text, view=view, mention_author=False)
    view.message = prompt_msg


async def delete_antispam_messages(messages: list[hf.RaiMessage]) -> None:
    for message in messages:
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass


async def add_antispam_delete_log_links(review: discord.Message, logger: "Logger",
                                        message_ids: list[int]) -> None:
    if not review.embeds:
        return
    urls = await logger.wait_for_delete_log_links(message_ids)
    if not urls:
        return

    embed = review.embeds[0].copy()
    source_index = next(index for index, field in enumerate(embed.fields) if field.name == "Source")
    embed.remove_field(source_index)
    links = []
    for index, url in enumerate(urls, start=1):
        suffix = f" ({index})" if len(urls) > 1 else ""
        links.append(f"[Link to deleted spam messages{suffix}]({url})")
    for field_value in utils.split_text_into_segments("\n".join(links)):
        if len(embed) + len("Source") + len(field_value) > 6000:
            break
        embed.add_field(name="Source", value=field_value, inline=False)

    try:
        await review.edit(embed=embed)
    except discord.HTTPException:
        pass


async def rollback_unposted_antispam_review(bot: "Rai",
                                            target: discord.Member,
                                            incident_entry: dict,
                                            expected_timeout: datetime,
                                            claim_key: tuple[int, int],
                                            claim_token: object) -> tuple[bool, str]:
    """Undo only the exact antispam timeout when its review cannot be posted."""
    cleared, status = await clear_matching_antispam_timeout(
        target.guild,
        target,
        expected_timeout,
        reason="Antispam review prompt could not be posted",
    )
    if cleared:
        guild_modlog = bot.db.get('modlog', {}).get(str(target.guild.id), {})
        user_modlog = guild_modlog.get(str(target.id), [])
        for index, entry in enumerate(user_modlog):
            if entry is incident_entry:
                del user_modlog[index]
                break
        release_antispam_claim(bot, claim_key, claim_token)
        return True, status

    # No review exists to release this claim later, so keep it until the
    # original timeout should expire instead of allowing duplicate sanctions.
    schedule_antispam_claim_release(
        bot,
        claim_key,
        claim_token,
        expected_timeout,
    )
    return False, status


async def send_antispam_timeout_dm(guild: discord.Guild,
                                   target: discord.Member,
                                   reason: str,
                                   expected_timeout: datetime) -> None:
    embed = utils.red_embed("")
    embed.title = f"You have been muted on {guild.name}"
    embed.color = discord.Color(int('ff8800', 16))
    timestamp = int(expected_timeout.timestamp())
    embed.add_field(
        name="Length",
        value=f"1h (will be unmuted on <t:{timestamp}> - <t:{timestamp}:R>)",
        inline=False,
    )
    embed.add_field(name="Reason", value=reason[:1024], inline=False)
    modbot = guild.get_member(MODBOT_ID)
    content = ""
    if modbot:
        embed.add_field(
            name="Questions about this mute?",
            value=f"Please send a message to {modbot.mention}.",
            inline=False,
        )
        content = f"Questions → {modbot.mention}"
    try:
        await utils.safe_send(target, content, embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        pass


async def report_antispam_review_failure(bot: "Rai",
                                         msg: hf.RaiMessage,
                                         failed_channel,
                                         detail: str) -> None:
    text = (
        f"Antispam timed out {msg.author.mention}, but Rai could not create or roll back "
        f"the review prompt. {detail} Please review user ID `{msg.author.id}` manually."
    )
    fallback_id = bot.db.get('mod_channel', {}).get(str(msg.guild.id))
    try:
        fallback_id = int(fallback_id) if fallback_id else None
    except (TypeError, ValueError):
        fallback_id = None
    fallback_channel = bot.get_channel(fallback_id) if fallback_id else None
    if (fallback_channel
            and fallback_channel != failed_channel
            and getattr(getattr(fallback_channel, 'guild', None), 'id', None) == msg.guild.id):
        try:
            await utils.safe_send(fallback_channel, text)
            return
        except Exception:
            pass
    print(text)


async def create_spanish_antispam_review(bot: "Rai",
                                         msg: hf.RaiMessage,
                                         reason: str,
                                         incidents_channel,
                                         claim_key: tuple[int, int],
                                         claim_token: object) -> Optional[AntispamReviewView]:
    """Apply a reversible timeout and post its Spanish-server staff review."""
    try:
        await msg.get_ctx()
        msg.ctx.author = msg.guild.me
    except (discord.Forbidden, discord.HTTPException, AttributeError):
        release_antispam_claim(bot, claim_key, claim_token)
        return None

    current_member = await current_antispam_member(msg.guild, msg.author)
    if current_member is None:
        release_antispam_claim(bot, claim_key, claim_token)
        try:
            await utils.safe_send(
                incidents_channel,
                f"Antispam matched {msg.author.mention}, but Rai could not verify their current "
                "timeout state, so no new sanction was applied.",
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return None

    existing_timeout = getattr(current_member, 'timed_out_until', None)
    if existing_timeout and existing_timeout > discord.utils.utcnow():
        release_antispam_claim(bot, claim_key, claim_token)
        try:
            await utils.safe_send(
                incidents_channel,
                f"Antispam matched {msg.author.mention}, but they already have an active timeout. "
                "Rai left that sanction unchanged.",
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return None

    expected_timeout = discord.utils.utcnow() + timedelta(hours=1)
    try:
        await msg.author.timeout(expected_timeout, reason=reason)
    except (discord.Forbidden, discord.HTTPException) as exc:
        release_antispam_claim(bot, claim_key, claim_token)
        try:
            await utils.safe_send(
                incidents_channel,
                f"Antispam matched {msg.author.mention}, but Rai could not apply the timeout: `{exc}`",
            )
        except (discord.Forbidden, discord.HTTPException):
            pass
        return None

    confirmed_member = await current_antispam_member(msg.guild, msg.author)
    confirmed_timeout = (
        getattr(confirmed_member, 'timed_out_until', None)
        if confirmed_member
        else None
    )
    if not antispam_timeout_matches(confirmed_timeout, expected_timeout):
        cleared, status = await rollback_unposted_antispam_review(
            bot,
            msg.author,
            {},
            expected_timeout,
            claim_key,
            claim_token,
        )
        if not cleared:
            await report_antispam_review_failure(
                bot,
                msg,
                incidents_channel,
                f"Rai could not verify the new timeout expiry. {status}",
            )
        return None

    try:
        modlog_config = hf.add_to_modlog(
            msg.ctx,
            msg.author,
            'Mute',
            reason,
            False,
            '1h',
        )
        user_modlog = modlog_config.get(str(msg.author.id), [])
        incident_entry = user_modlog[-1]
        if not isinstance(incident_entry, dict):
            raise TypeError("The antispam mute modlog entry was not a dictionary")
    except Exception as exc:
        cleared, status = await rollback_unposted_antispam_review(
            bot,
            msg.author,
            {},
            expected_timeout,
            claim_key,
            claim_token,
        )
        if not cleared:
            await report_antispam_review_failure(
                bot,
                msg,
                incidents_channel,
                f"Modlog setup failed (`{exc}`). {status}",
            )
        return None

    view = None
    try:
        incident_id = str(msg.id)
        incident_entry['antispam_incident_id'] = incident_id
        incident_entry['antispam_timeout_until'] = expected_timeout.isoformat()
        await send_antispam_timeout_dm(
            msg.guild,
            msg.author,
            reason,
            expected_timeout,
        )
        view = AntispamReviewView(
            bot,
            msg.author,
            reason,
            incident_id,
            expected_timeout,
            claim_key,
            claim_token,
        )
        embed = utils.red_embed(reason)
        embed.title = "General antispam review"
        image_count = sum(
            (attachment.content_type or "").startswith("image/")
            for attachment in msg.attachments
        )
        if image_count:
            embed.add_field(
                name="Attachments",
                value="1 image" if image_count == 1 else f"{image_count} images",
                inline=False,
            )
        embed.add_field(name="User", value=f"{msg.author} ({msg.author.id})", inline=False)
        embed.add_field(name="Initial action", value="Timed out for one hour", inline=False)
        embed.add_field(name="Source", value=f"[Jump to message]({msg.jump_url})", inline=False)
        prompt_text = (
            f"Review the antispam timeout for {msg.author.mention}. "
            "Ban the user or mark this as a false alarm."
        )
        view.message = await utils.safe_send(
            incidents_channel,
            prompt_text,
            embed=embed,
            view=view,
        )
    except Exception as exc:
        if view:
            view.stop()
        cleared, status = await rollback_unposted_antispam_review(
            bot,
            msg.author,
            incident_entry,
            expected_timeout,
            claim_key,
            claim_token,
        )
        if not cleared:
            await report_antispam_review_failure(
                bot,
                msg,
                incidents_channel,
                f"Review setup failed (`{exc}`). {status}",
            )
        return None

    if view.message is None:
        cleared, status = await rollback_unposted_antispam_review(
            bot,
            msg.author,
            incident_entry,
            expected_timeout,
            claim_key,
            claim_token,
        )
        if not cleared:
            await report_antispam_review_failure(
                bot,
                msg,
                incidents_channel,
                status,
            )
        view.stop()
        return None
    # The spam message is deleted next, so link the timeout's modlog entry to its review instead.
    incident_entry['jump_url'] = view.message.jump_url
    return view


async def resolve_spanish_antispam_review_channel(bot: "Rai", guild: discord.Guild):
    channel = guild.get_channel_or_thread(SP_INCIDENTS_CHANNEL_ID)
    if not channel:
        try:
            channel = await guild.fetch_channel(SP_INCIDENTS_CHANNEL_ID)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            channel = None
    if channel and callable(getattr(channel, 'send', None)):
        return channel

    fallback_id = bot.db.get('mod_channel', {}).get(str(guild.id))
    try:
        fallback_id = int(fallback_id) if fallback_id else None
    except (TypeError, ValueError):
        fallback_id = None
    fallback_channel = bot.get_channel(fallback_id) if fallback_id else None
    if (fallback_channel
            and getattr(getattr(fallback_channel, 'guild', None), 'id', None) == guild.id
            and callable(getattr(fallback_channel, 'send', None))):
        return fallback_channel
    return None


class Message(commands.Cog):
    def __init__(self, bot: "Rai"):
        self.bot = bot
        self.ignored_characters = []
        self.sid = SentimentIntensityAnalyzer()
        self.hardcore_audit = HardcoreAudit(AUDIT_PATH)
        self.hardcore_session_corpus = session_corpus(AUDIT_PATH.with_name("corpus-attribution.json"))

        global on_message_functions
        self.all_tasks = {func['func'] for func in on_message_functions}

        lingua_languages_one = [Language.SPANISH, Language.ENGLISH]
        lingua_languages_two = [Language.FRENCH, Language.ARABIC, Language.PORTUGUESE, Language.JAPANESE,
                                Language.TAGALOG, Language.GERMAN, Language.RUSSIAN, Language.ITALIAN]
        self.lingua_detector_eng_sp = LanguageDetectorBuilder.from_languages(
            *lingua_languages_one).build()
        self.lingua_detector_full = LanguageDetectorBuilder.from_languages(
            *(lingua_languages_one + lingua_languages_two)).build()

    def cog_load(self):
        self.expire_hardcore_audit.start()

    def cog_unload(self):
        self.expire_hardcore_audit.cancel()

    @tasks.loop(hours=1)
    async def expire_hardcore_audit(self):
        try:
            await asyncio.to_thread(self.hardcore_audit.expire)
        except (OSError, sqlite3.Error):
            logging.warning("Could not expire hardcore audit records", exc_info=True)

    @commands.Cog.listener()
    @hf.basic_timer(5)
    async def on_message(self, msg_in: discord.Message):
        if not msg_in.guild:
            # RaiMessage assumes all messages are in a guild
            return
        
        rai_message = hf.RaiMessage(msg_in)

        # if you want something to happen everytime you say something for debugging, put it here
        if rai_message.author.id == self.bot.owner_id:
            pass

        # ignore any non-standard discord user messages
        if rai_message.webhook_id:
            return
        if rai_message.guild and not isinstance(rai_message.author, discord.Member):
            return

        try:
            lang_check_task = utils.asyncio_task(
                time_task(self.lang_check, rai_message, time_threshold=5))
            rai_message.detected_lang, rai_message.hardcore = await lang_check_task
            # will add slight delay as we wait for this

            # run all tasks in a batch
            await asyncio.gather(*(task(self, rai_message) for task in self.all_tasks))
        except Exception as e:
            # to avoid infinite loops: if Rai throws an error, log it and continue
            if rai_message.author.id == self.bot.user.id:  # pyright: ignore[reportOptionalMemberAccess]
                print(
                    f"Exception in message sent by bot {rai_message.author.name}:\n", e)
                traceback.print_exc()
            else:
                raise

    async def lang_check(self, msg: hf.RaiMessage) -> tuple[str | None, bool | None]:
        """
        Will check if above 3 characters + hardcore, or if above 15 characters + stats
        :param msg:
        :return:
        """
        if not msg.guild:
            return None, None
        detected_lang = None
        hardcore = False
        if str(msg.guild.id) not in self.bot.stats:
            return None, False
        stripped_msg = utils.rem_emoji_url(msg)
        check_lang = False

        if msg.guild.id == SP_SERVER_ID and len(stripped_msg):
            forced_hardcore = forced_hardcore_applies(
                msg, self.bot.db.get('forcehardcore', []))
            if (forced_hardcore or '*' not in msg.content) \
                    and stripped_msg[0] not in '=;>' and len(stripped_msg) > 15:
                if isinstance(msg.channel, discord.Thread):
                    channel_id = msg.channel.parent.id  # pyright: ignore[reportOptionalMemberAccess]
                elif isinstance(msg.channel, (discord.TextChannel, discord.VoiceChannel)):
                    channel_id = msg.channel.id
                else:
                    return None, False

                hardcore_config = self.bot.db.get('hardcore', {}).get(str(SP_SERVER_ID))

                # Forced channels bypass the normal role and ignored-channel checks.
                if forced_hardcore:
                    check_lang = True
                    hardcore = True

                # check for unregistered DB
                elif not isinstance(hardcore_config, dict):
                    return None, False

                else:
                    nightmare_hardcore_role = msg.guild.get_role(SP_NIGHTMARE_HARDCORE_ROLE_ID)
                    has_nightmare = (
                        nightmare_hardcore_role in msg.author.roles
                        if nightmare_hardcore_role else False
                    )
                    ignored_channels = hardcore_config.get('ignore', [])

                    # check if ignored channel
                    if channel_id in ignored_channels and not has_nightmare:
                        pass

                    # check if ignored category
                    elif getattr(msg.channel.category, 'id', 0) in ignored_channels and not has_nightmare:
                        pass

                    # else, process hardcore roles
                    else:
                        all_roles = [msg.guild.get_role(role_id) for role_id in SP_HARDCORE_ROLE_IDS]
                        for role in all_roles:
                            if role and role in msg.author.roles:
                                check_lang = True
                                hardcore = True
                                break

        if str(msg.guild.id) in self.bot.stats:
            if len(stripped_msg) > 15 and self.bot.stats[str(msg.guild.id)].get('enable', None):
                check_lang = True

        # make exception for a reply starting with "> "... it's probably someone correcting someone else
        if msg.reference and msg.content.startswith("> "):
            check_lang = False

        if check_lang:
            try:
                if msg.guild.id in [SP_SERVER_ID, 1112421189739090101] and msg.channel.id != 817074401680818186:
                    if hasattr(self.bot, 'langdetect'):
                        detected_lang: Optional[str] = hf.detect_language(
                            stripped_msg)
                        if hardcore and not (
                            DELETE_LOG_EXCLUDED_CHANNEL_IDS
                            & {msg.channel.id, channel_id}
                        ):
                            msg.hardcore_evaluation = HardcoreEvaluation(
                                mode="forced" if forced_hardcore else "personal",
                                original_text=msg.content,
                                classifier_input=stripped_msg,
                                author_id=msg.author.id,
                                channel_id=msg.channel.id,
                                corpus=(
                                    getattr(self.bot.langdetect, "rai_corpus_identity", None)
                                    or getattr(self, "hardcore_session_corpus", None)
                                    or "unknown"
                                ),
                            )
                    else:
                        return None, False
                else:
                    return None, False
            except (HTTPError, TimeoutError, urllib.error.URLError):
                pass
        return detected_lang, hardcore

    @on_message_function()
    async def test_long_function(self, msg: hf.RaiMessage):
        # only work on messages from bot owner
        if msg.author.id != self.bot.owner_id:
            return
        if msg.channel.id != 1330798440052949024:
            return
        time.sleep(5)

    @on_message_function()
    async def test_async_wait(self, msg: hf.RaiMessage):
        # only work on messages from bot owner
        if msg.author.id != self.bot.owner_id:
            return
        if msg.channel.id != 1331494671620509699:
            return
        await asyncio.sleep(5)

    @on_message_function(allow_bots=True)
    async def log_bot_messages(self, msg: hf.RaiMessage):
        if not getattr(self.bot, "bot_message_queue", None):
            self.bot.bot_message_queue = hf.MessageQueue(maxlen=100)
        if msg.author.bot:
            self.bot.bot_message_queue.add_message(msg)

    @on_message_function(allow_bots=True)
    async def replace_tatsumaki_posts(self, msg: hf.RaiMessage):
        if msg.content in ['t!serverinfo', 't!server', 't!sinfo', '.serverinfo', '.sinfo']:
            if msg.guild.id in [JP_SERVER_ID, SP_SERVER_ID, RY_SERVER_ID]:
                await msg.get_ctx()
                serverinfo: commands.Command = self.bot.get_command(
                    "serverinfo")
                # noinspection PyTypeChecker
                await msg.ctx.invoke(serverinfo)

    @on_message_function(allow_bots=True)
    async def post_modlog_in_reports(self, msg: hf.RaiMessage):
        mini_id = str(msg.id)[-3:]
        t1 = time.perf_counter()

        # old report system, modbot posts a message to a channel, then creates a thread on it
        if not isinstance(msg.channel, discord.Thread):
            if msg.author.id != MODBOT_ID:
                return  # only look for thread opening messages from modbot

            await asyncio.sleep(1)  # wait for the generation of the thread

            try:
                thread = msg.channel.get_thread(msg.id)
            except AttributeError:
                return  # failed to get thread, give up

            if thread:
                msg.channel = thread
                content = msg.content
            else:
                return  # failed to get thread, give up again

        # new report system, it's a forum channel so threads are created first, all messages are in threads
        else:
            content = msg.content

        if getattr(msg.channel.owner, "id", 0) != MODBOT_ID:  # modbot
            return
        if msg.author.id != MODBOT_ID:
            return

        # if it's the first message of the thread, ignore all the text past "Recent reports:"
        if msg.id == msg.channel.id:
            content = content.split("**__Recent reports:__**")[0]

        elif content.startswith(">>> "):
            # Strip the reporter's mention from the relayed message header.
            content = re.sub(r">>> <@!?\d{17,22}>: ", "", content)
        else:
            return

        modlog: commands.Command = self.bot.get_command("modlog")
        await msg.get_ctx()

        # Search for direct mentions of IDs
        user_ids = re.findall(r"<?@?!?(\d{17,19})>?", content)
        user_ids = set(user_ids)  # eliminate duplicate IDs
        for user_id in user_ids:
            try:
                user_id = int(user_id)
            except ValueError:
                continue
            user: discord.Member = msg.guild.get_member(user_id)
            if not user:
                try:
                    _: discord.User = await self.bot.fetch_user(user_id)
                    # if found, then keep going, I just want to see if the user *exists* or not
                except (discord.NotFound, discord.HTTPException):
                    continue
            # noinspection PyTypeChecker
            await msg.ctx.invoke(modlog, id_in=str(user_id))

        # Search for usernames like Ryry013#1234
        usernames = re.findall(r"(\S+)#(\d{4})", content)
        usernames = set(usernames)  # eliminate duplicate usernames
        for username in usernames:
            user: discord.Member = discord.utils.get(
                msg.guild.members, name=username[0], discriminator=username[1])
            if user:
                if user.id in user_ids:
                    continue
                # noinspection PyTypeChecker
                await msg.ctx.invoke(modlog, id_in=str(user.id))

    @on_message_function()
    async def log_ciri_warnings(self, msg: hf.RaiMessage):
        if msg.guild.id != JP_SERVER_ID or not msg.content.startswith(","):
            return

        parts = msg.content.split(maxsplit=1)
        if len(parts) != 2 or parts[0] not in {",warn", ",log"}:
            return

        args_str, silent_flags = ciri.SILENT_WARNING_FLAG.subn("", parts[1])
        args = hf.args_discriminator(args_str.strip())
        if not args.user_ids:
            return

        silent = parts[0] == ",log" or bool(silent_flags)
        await msg.get_ctx()
        for user_id in dict.fromkeys(args.user_ids):
            user = msg.guild.get_member(user_id)
            if not user:
                try:
                    user = await self.bot.fetch_user(user_id)
                except discord.NotFound:
                    continue
            modlog_entry = hf.ModlogEntry(event="Log" if silent else "Warning",
                                          user=user,
                                          guild=msg.guild,
                                          ctx=msg.ctx,
                                          silent=silent,
                                          reason=args.reason.strip()
                                          )
            modlog_entry.add_to_modlog()

    # ### Add to MessageQueue
    @on_message_function()
    async def add_to_message_queue(self, msg: hf.RaiMessage):
        # only add messages to queue for servers that have edited messages or deleted messages logging enabled
        if not any([self.bot.db['deletes'].get(str(msg.guild.id), {}).get('enable', False),
                    self.bot.db['edits'].get(str(msg.guild.id), {}).get('enable', False)]):
            if msg.guild.id != SP_SERVER_ID:
                return
        self.bot.message_queue.add_message(msg)

    # ### ban users from sensitive_topics on spanish server
    @on_message_function()
    async def ban_from_sens_top(self, msg: hf.RaiMessage):
        banned_role_id = 1163181663459749978
        sensitive_topics_id = 1030545378577219705
        role = msg.guild.get_role(banned_role_id)
        if msg.channel.id != sensitive_topics_id:
            return
        if role not in msg.author.roles:
            return

        try:
            await msg.delete()
            await msg.author.send(
                "You are not allowed to use that channel. Here is the message you tried to send:")
            await msg.author.send(msg.content)
        except (discord.Forbidden, discord.HTTPException):
            pass

    @on_message_function()
    async def wordsnake_channel(self, msg: hf.RaiMessage):
        if msg.channel.id != 1089515759593603173:
            return

        if not hasattr(self.bot, 'last_wordsnake_word'):
            self.bot.last_wordsnake_word = None

        if not msg.content:
            return

        def add_word_to_database(word_to_add):
            if 'wordsnake' not in self.bot.db:
                self.bot.db['wordsnake'] = {word_to_add: 1}
            else:
                self.bot.db['wordsnake'][word_to_add] = self.bot.db['wordsnake'].setdefault(
                    word_to_add, 0) + 1

            return self.bot.db['wordsnake'][word_to_add]

        new_word = msg.content.split('\n')[0].casefold()
        new_word = new_word.translate(str.maketrans(
            '', '', string.punctuation))  # remove punctuation
        new_word = new_word.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o") \
            .replace("ú", "u")
        new_word = utils.rem_emoji_url(new_word)

        if not new_word:
            return

        while new_word.endswith(" "):
            new_word = new_word[:-1]

        while new_word.startswith(" "):
            new_word = new_word[1:]

        if self.bot.last_wordsnake_word:
            last_word = self.bot.last_wordsnake_word
            if new_word[0] == last_word[-1]:
                number_of_times_used = add_word_to_database(new_word)
                if number_of_times_used == 1:
                    emoji = '🌟'
                # elif number_of_times_used == 2:
                #     emoji = '⭐'
                else:
                    emoji = None

                if emoji:
                    try:
                        await msg.add_reaction(emoji)
                    except (discord.Forbidden, discord.HTTPException):
                        pass
            else:
                try:
                    await msg.delete()
                    await msg.channel.send(f"Please send a word starting with the letter `{last_word[-1]}`.")
                    instructions = ("You have to create a word starting with the last letter of the previous word."
                                    "\n→ e.g.: dat**a**, **a**moun**t**, **t**omat**o**, **o**wn ..."
                                    "\n・You can use either English or Spanish words"
                                    "\n\nTienes que crear una palabra que empiece con la última letra de la "
                                    "palabra anterior"
                                    "\n→ p.ej: dad**o**, **o**le**r**, **r**atón, **n**ariz ..."
                                    "\n・Participa usando palabras en inglés, o en español")
                    await msg.author.send(instructions)
                except (discord.Forbidden, discord.HTTPException):
                    pass
                return

        self.bot.last_wordsnake_word = new_word

    @on_message_function()
    async def guild_stats(self, msg: hf.RaiMessage):
        config: dict = self.bot.db['guildstats']
        if str(msg.guild.id) not in config:
            config[str(msg.guild.id)] = {'messages': {}, 'commands': {}}
        config = config[str(msg.guild.id)]['messages']
        date_str = discord.utils.utcnow().strftime("%Y%m%d")
        config[date_str] = config.setdefault(date_str, 0) + 1

    @on_message_function()
    async def wordfilter(self, msg: hf.RaiMessage):
        """
        This catches new users based on admin-set commands in the ;wordfilter command.
        """
        if not msg.guild.me.guild_permissions.ban_members:
            return
        if str(msg.guild.id) not in self.bot.db['wordfilter']:
            return
        config = self.bot.db['wordfilter'][str(msg.guild.id)]
        if not config:
            return

        try:
            time_ago = discord.utils.utcnow() - msg.author.joined_at
        except AttributeError:  # 'User' object has no attribute 'joined_at'
            return

        for filter_word in config:
            if msg.content:
                if re.search(filter_word, msg.content, flags=re.I):
                    if time_ago < timedelta(minutes=int(config[filter_word])):
                        reason = f"Rai automatic word filter ban:\n{msg.content}"[
                            :512]
                        if len(reason) > 509:
                            reason = reason[:509] + "..."
                        try:
                            await asyncio.sleep(1)
                            await msg.delete()
                        except (discord.Forbidden, discord.NotFound):
                            pass
                        try:
                            await asyncio.sleep(3)
                            await msg.author.ban(reason=reason)
                        except (discord.Forbidden, discord.HTTPException):
                            pass

    # """Ping me if someone says my name"""

    @on_message_function()
    async def mention_ping(self, msg: hf.RaiMessage):
        cont = str(msg.content).casefold()

        if msg.author.id == 202995638860906496:
            return

        to_check_words = ['ryry', 'ryan', 'らいらい', 'ライライ', '来雷', '雷来']

        if msg.guild.id in [254463427949494292,  # french server
                            970703212107661402,  # english server
                            116379774825267202]:  # nihongo to eigo server
            # There's a popular user named "Ryan" in these two servers
            to_check_words.remove('ryan')

        try:
            ryry = msg.guild.get_member(202995638860906496)
            if not ryry:
                return
            try:
                if not msg.channel.permissions_for(msg.guild.get_member(202995638860906496)).read_messages:
                    return  # I ain't trying to spy on people
            except discord.ClientException:
                # probably a message in a forum channel thread without a parent channel
                # breaks since pycord doesn't support forums yet
                return

        except AttributeError:
            pass

        found_word = False
        ignored_words = ['ryan gosling', 'ryan reynold']
        for ignored_word in ignored_words:
            if ignored_word in cont.casefold():  # why do people say these so often...
                cont = re.sub(ignored_word, '', cont, flags=re.IGNORECASE)
            # if msg.guild:
            #     if msg.guild.id == SP_SERVER_ID:
            #         cont = re.sub(r'ryan', '', cont, flags=re.IGNORECASE)

        for to_check_word in to_check_words:
            # if word in cont.casefold(self, msg: hf.RaiMessage):
            if re.search(fr"(^| |\.){to_check_word}($|\W)", cont.casefold()):
                found_word = True

        if found_word:
            spam_chan = self.bot.get_channel(RYRY_SPAM_CHAN)
            await spam_chan.send(
                f'**By {msg.author.name} in {msg.channel.mention}** ({msg.channel.name}): '
                f'\n{msg.content}'
                f'\n{msg.jump_url}'[:2000])

    @on_message_function()
    async def ori_mention_ping(self, msg: hf.RaiMessage):
        cont = str(msg.content).casefold()
        ori_id = 581324505331400733

        if msg.author.id == ori_id:
            return

        to_check_words = ['ori', 'fireside', 'oriana', 'pasapalabra']

        try:
            ori = msg.guild.get_member(ori_id)
            if not ori:
                return
            try:
                if not msg.channel.permissions_for(msg.guild.get_member(ori_id)).read_messages:
                    return  # I ain't trying to spy on people
            except discord.ClientException:
                # probably a message in a forum channel thread without a parent channel
                # breaks since pycord doesn't support forums yet
                return

        except AttributeError:
            pass

        found_word = False
        ignored_words = []
        for ignored_word in ignored_words:
            if ignored_word in cont.casefold():  # why do people say these so often...
                cont = re.sub(ignored_word, '', cont, flags=re.IGNORECASE)

        for to_check_word in to_check_words:
            if re.search(fr"(^| |\.){to_check_word}($|\W)", cont.casefold()):
                found_word = True

        if found_word:
            spam_chan = self.bot.get_channel(1046904828015677460)
            await spam_chan.send(
                f'<@{ori_id}>\n**By {msg.author.name} in {msg.channel.mention}** ({msg.channel.name}): '
                f'\n{msg.content}'
                f'\n{msg.jump_url}'[:2000])

    # """Self mute"""

    @on_message_function()
    async def self_mute(self, msg: hf.RaiMessage):
        try:
            if self.bot.db['selfmute'][str(msg.guild.id)][str(msg.author.id)]['enable']:
                try:
                    await msg.delete()
                except (discord.Forbidden, discord.NotFound):
                    pass
        except KeyError:
            pass

    # """Owner self mute"""

    @on_message_function()
    async def owner_self_mute(self, msg: hf.RaiMessage):
        try:
            if self.bot.selfMute and msg.author.id == self.bot.owner_id:
                try:
                    await msg.delete()
                except (discord.Forbidden, discord.NotFound):
                    pass
        except AttributeError:
            pass

    # """check for mutual servers of banned users"""

    @on_message_function()
    async def check_guilds(self, msg: hf.RaiMessage):
        if msg.guild.id == MODCHAT_SERVER_ID:
            async def check_user(content):
                bans_channel = msg.channel
                re_result = re.findall(r'(?:^| |\n)(\d{17,22})', content)
                users = []
                if re_result:
                    for user_id in [int(user_id) for user_id in re_result]:
                        if user_id == 270366726737231884:
                            continue
                        user = self.bot.get_user(user_id)
                        if user:
                            users.append(user)
                for user in users:
                    await hf.ban_check_servers(self.bot, bans_channel, user, ping=False, embed=None)

            await check_user(msg.content)
            for embed in msg.embeds:
                if embed.description:
                    await check_user(embed.description)

    # """chinese server banned words"""

    # @on_message_function()
    # async def chinese_server_banned_words(self, msg: hf.RaiMessage):
    #     words = ['动态网自由门', '天安門', '天安门', '法輪功', '李洪志', 'Free Tibet', 'Tiananmen Square',
    #              '反右派鬥爭', 'The Anti-Rightist Struggle', '大躍進政策', 'The Great Leap Forward', '文化大革命',
    #              '人權', 'Human Rights', '民運', 'Democratization', '自由', 'Freedom', '獨立', 'Independence']
    #     if msg.guild.id not in [CH_SERVER_ID, 494502230385491978, CL_SERVER_ID, RY_SERVER_ID]:
    #         return
    #     word_count = 0
    #     for word in words:
    #         if word in msg.content:
    #             word_count += 1
    #         if word_count == 5:
    #             mod_channel = self.bot.get_channel(self.bot.db['mod_channel'][str(msg.guild.id)])
    #             log_channel = self.bot.get_channel(self.bot.db['bans'][str(msg.guild.id)]['channel'])
    #             if discord.utils.utcnow() - msg.author.joined_at > timedelta(minutes=60):
    #                 await utils.safe_send(mod_channel,
    #                                       f"Warning: {msg.author.name} may have said the banned words spam message"
    #                                       f"\nMessage was posted in {msg.channel.mention}.  Message:"
    #                                       f"\n```{msg.content}"[:1995] + '```')
    #                 return
    #             try:
    #                 await msg.delete()
    #             except discord.Forbidden:
    #                 await utils.safe_send(mod_channel,
    #                                       "Rai is lacking the permission to delete messages for the Chinese "
    #                                       "spam message.")
    #             except discord.NotFound:
    #                 pass

    #             try:
    #                 await asyncio.sleep(3)
    #                 await msg.author.ban(reason=f"Automatic ban: Chinese banned words spam\n"
    #                                             f"{msg.content[:100]}", delete_message_seconds=1 * 60 * 60 * 24)
    #             except discord.Forbidden:
    #                 await utils.safe_send(mod_channel,
    #                                       "I tried to ban someone for the Chinese spam message, but I lack "
    #                                       "the permission to ban users.")

    #             await utils.safe_send(log_channel, f"Banned {msg.author} for the banned words spam message."
    #                                                f"\nMessage was posted in {msg.channel.mention}.  Message:"
    #                                                f"\n```{msg.content}"[:1850] + '```')

    #             return

    @on_message_function()
    async def ping_sesion_mod(self, msg: hf.RaiMessage):
        """When the staff role is pinged on the Spanish server,
        this module will ping the Sesion Mod role as well"""
        SESION_CATEGORY_ID = 362398483174522885
        STAFF_ROLE_ID = 642782671109488641
        SESION_MOD_ROLE_ID = 830821949382983751
        if getattr(msg.channel.category, "id", 0) == SESION_CATEGORY_ID:
            if str(STAFF_ROLE_ID) in msg.content:
                ping = f"<@&{SESION_MOD_ROLE_ID}>"
            elif str(SESION_MOD_ROLE_ID) in msg.content:
                ping = f"<@&{STAFF_ROLE_ID}>"
            else:
                return
        else:
            return

        if msg.reference:
            if isinstance(msg.reference.resolved, discord.Message):
                await msg.reference.resolved.reply(ping)
            else:
                await msg.reply(ping)
        else:
            await msg.reply(ping)

        if str(SESION_MOD_ROLE_ID) in msg.content:
            ai_cog = self.bot.get_cog("AI")
            if ai_cog:
                await ai_cog.mods_ping(msg)

    @on_message_function()
    async def super_watch(self, msg: hf.RaiMessage):
        """
        This function will send a message to the super_watch channel if a user is mentioned in a message
        """
        try:
            config = self.bot.db['super_watch'][str(msg.guild.id)]
        except KeyError:
            return

        if not hasattr(msg.author, "guild"):
            return  # idk why this should be an issue, but it returned an error once

        mentioned: Optional[discord.Member] = None
        for user_id in config['users']:
            if user_id in msg.content:
                user = msg.guild.get_member(int(user_id))
                if user:
                    mentioned = user

        if str(msg.author.id) in config['users'] or mentioned:
            desc = "❗ "
            which = 'sw'
        elif hf.count_messages(msg.author.id, msg.guild) < 10 and config.get('enable', None):
            minutes_ago_created = int(
                ((discord.utils.utcnow() - msg.author.created_at).total_seconds()) // 60)
            if minutes_ago_created > 60 or msg.channel.id == SP_SERVER_ID:
                return
            desc = '🆕 '
            which = 'new'
        else:
            return

        if mentioned:
            desc += f"**{str(mentioned)}** ({mentioned.id}) mentioned by {str(msg.author)} ({msg.author.id})"
        else:
            desc += f"**{str(msg.author)}** ({msg.author.id})"
        emb = discord.Embed(description=desc, color=0x00FFFF,
                            timestamp=discord.utils.utcnow())
        emb.set_footer(text=f"#{msg.channel.name}")

        link = f"\n([Jump URL]({msg.jump_url})"
        if which == 'sw':
            if config['users'].get(str(msg.author.id), None):
                link += f" － [Entry Reason]({config['users'][str(msg.author.id)]})"
        link += ')'
        emb.add_field(name="Message:",
                      value=msg.content[:1024 - len(link)] + link)

        await utils.safe_send(self.bot.get_channel(config['channel']), embed=emb)

    @on_message_function()
    async def vader_sentiment_analysis(self, msg: hf.RaiMessage):
        if not msg.content:
            return

        if not self.bot.stats.get(str(msg.guild.id), {'enable': False})['enable']:
            return

        if msg.detected_lang != 'en' and msg.guild.id != RY_SERVER_ID:
            return

        to_calculate = msg.content
        show_result = False
        if msg.content.startswith(";sentiment "):
            if not re.search(r"^;sentiment (?:@.*|<?@?!?\d{17,22}>?)", msg.content):
                to_calculate = msg.content.replace(";sentiment ", "")
                show_result = True

        sentiment = self.sid.polarity_scores(to_calculate)
        # above returns a dict like {'neg': 0.0, 'neu': 1.0, 'pos': 0.0, 'compound': 0.0}

        if show_result:
            pos = sentiment['pos']
            neu = sentiment['neu']
            neg = sentiment['neg']
            await utils.safe_send(msg.channel, f"Your sentiment score for the above message:"
                                  f"\n- Positive / Neutral / Negative: +{pos} / n{neu} / -{neg}"
                                  f"\n- Overall: {sentiment['compound']}"
                                  f"\nNote this program is often wrong, and can only check English. If using "
                                  f"this command returned nothing, it means the program couldn't judge "
                                  f"your message.")

        sentiment = sentiment['compound']

        if 'sentiments' not in self.bot.db:
            self.bot.db['sentiments'] = {}

        if str(msg.guild.id) not in self.bot.db['sentiments']:
            self.bot.db['sentiments'][str(msg.guild.id)] = {}
        config = self.bot.db['sentiments'][str(msg.guild.id)]
        user_id = str(msg.author.id)
        user_sentiment = config.get(user_id)

        if isinstance(user_sentiment, list):
            user_sentiment = {
                'count': len(user_sentiment),
                'sum': float(sum(user_sentiment)),
            }
        elif not isinstance(user_sentiment, dict):
            user_sentiment = {'count': 0, 'sum': 0.0}

        count = max(int(user_sentiment.get('count', 0)), 0)
        total = float(user_sentiment.get('sum', 0.0))

        if count < 1000:
            count += 1
            total += sentiment
        else:
            count = 1000
            total = total - (total / 1000) + sentiment

        config[user_id] = {'count': count, 'sum': total}

    # """Message counting"""

    # 'stats':
    #     guild id: str:
    #         'enable' = True/False
    #         'messages' (for ,u):
    #             {20200403:
    #                 {user id: str:
    #                   'emoji': {emoji1: 1, emoji2: 3},
    #                   'lang': {'en': 25, 'sp': 30},
    #                   'channels': {
    #                     channel id: str: 30,
    #                     channel id: str: 20}
    #                   'activity': {
    #                     channel id: str: 30,
    #                     channel id: str: 20}
    #                 user_id2:
    #                   emoji: {emoji1: 1, emoji2: 3},
    #                   lang: {'en': 25, 'sp': 30},
    #                   channels: {
    #                     channel1: 40,
    #                     channel2: 10}
    #                 ...}
    #             20200404:
    #                 {user_id1:
    #                   emoji: {emoji1: 1, emoji2: 3},
    #                   lang: {'en': 25, 'sp': 30},
    #                   channels: {
    #                     channel1: 30,
    #                     channel2: 20}
    #                 user_id2:
    #                   emoji: {emoji1: 1, emoji2: 3},
    #                   lang: {'en': 25, 'sp': 30},
    #                   channels: {
    #                     channel1: 40,
    #                     channel2: 10}
    #                 ...}
    #             ...

    @on_message_function()
    async def msg_count(self, msg: hf.RaiMessage):
        if str(msg.guild.id) not in self.bot.stats:
            return
        if not self.bot.stats[str(msg.guild.id)]['enable']:
            return

        config = self.bot.stats[str(msg.guild.id)]
        author = str(msg.author.id)
        channel = msg.channel

        date_str = discord.utils.utcnow().strftime("%Y%m%d")
        if date_str not in config['messages']:
            config['messages'][date_str] = {}
        today = config['messages'][date_str]

        if isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
            channel = str(msg.channel.id)
        elif isinstance(channel, discord.Thread):
            if msg.channel.parent_id:
                channel = str(msg.channel.parent_id)
            else:
                return
        else:
            return

        # message count
        today.setdefault(author, {})
        today[author].setdefault('channels', {})
        today[author]['channels'][channel] = today[author]['channels'].get(
            channel, 0) + 1

        # activity score
        # if "activity" not in config:
        #     config['activity'] = {date_str: {}}
        #
        # activity: dict = config['activity'].setdefault(date_str, {})
        today[author].setdefault('activity', {})

        if not hasattr(self.bot, "last_message"):
            self.bot.last_message = {}
        if author not in self.bot.last_message:
            self.bot.last_message[author] = {}
        last_message_timestamp = self.bot.last_message[author].setdefault(
            channel, 0)
        utcnow_timestamp = discord.utils.utcnow().timestamp()
        # if msg.author.id == self.bot.owner_id:
        #     await hf.send_to_test_channel(last_message_timestamp, utcnow_timestamp, author, channel)
        if utcnow_timestamp - last_message_timestamp > 60:
            today[author]['activity'][channel] = today[author]['activity'].get(
                channel, 0) + 5
            self.bot.last_message[author][channel] = utcnow_timestamp

        # emojis
        emojis = re.findall(r':([A-Za-z0-9_]+):', msg.content)
        for character in msg.content:
            if is_emoji(character):
                emojis.append(character)
            if utils.is_ignored_emoji(character) and character not in self.ignored_characters:
                self.ignored_characters.append(character)

        if emojis:
            today[author].setdefault('emoji', {})
            for emoji in emojis:
                if emoji in ['、']:
                    continue
                today[author]['emoji'][emoji] = today[author]['emoji'].get(
                    emoji, 0) + 1
        if msg.detected_lang:  # language is detected in separate lang_check function
            today[author].setdefault('lang', {})
            today[author]['lang'][msg.detected_lang] = today[author]['lang'].get(
                msg.detected_lang, 0) + 1
            today[author].setdefault('lang_messages', {})
            today[author]['lang_messages'].setdefault(msg.detected_lang, [])
            language_links = today[author]['lang_messages'][msg.detected_lang]
            language_links.append(msg.jump_url)
            if len(language_links) > MAX_LANGUAGE_LINKS_PER_DAY:
                language_links[:] = language_links[-MAX_LANGUAGE_LINKS_PER_DAY:]

    @on_message_function()
    async def uhc_check(self, msg: hf.RaiMessage):
        await hf.uhc_check(msg)

    # @on_message_function()
    # async def cn_lang_check(self, msg, check_hardcore_role=True):
    #     if msg.guild.id not in [CH_SERVER_ID, CL_SERVER_ID]:
    #         return
    #     content = re.sub("^(>>>|>) .*$\n?", "", msg.content, flags=re.M)  # removes lines that start with a quote
    #     if len(content) > 3:
    #         if check_hardcore_role:
    #             try:
    #                 role = msg.guild.get_role(self.bot.db['hardcore'][str(msg.guild.id)]['role'])
    #             except (KeyError, AttributeError):
    #                 return

    #             if not hasattr(msg.author, 'roles'):
    #                 return
    #             if role not in msg.author.roles:
    #                 return

    #         learning_eng = msg.guild.get_role(ENG_ROLE[msg.guild.id])  # this function is only called for two guilds

    #         ratio = utils.jpenratio(content)
    #         if ratio is not None:  # it might be "0" so I can't do "if ratio"
    #             if learning_eng in msg.author.roles:
    #                 if ratio < .55:
    #                     try:
    #                         await msg.delete()
    #                     except discord.NotFound:
    #                         pass
    #                     if len(content) > 30:
    #                         await hf.long_deleted_msg_notification(msg)
    #             else:
    #                 if ratio > .45:
    #                     try:
    #                         await msg.delete()
    #                     except discord.NotFound:
    #                         pass
    #                     if len(content) > 60:
    #                         await hf.long_deleted_msg_notification(msg)

    # @on_message_function()
    # async def chinese_server_hardcore_mode(self, msg: hf.RaiMessage):
    #     if msg.guild.id in [CH_SERVER_ID, CL_SERVER_ID]:
    #         try:
    #             if msg.channel.id in self.bot.db['forcehardcore']:
    #                 await self.cn_lang_check(msg, check_hardcore_role=False)

    #             else:
    #                 if isinstance(msg.channel, discord.Thread):
    #                     channel_id = msg.channel.parent.id
    #                 elif isinstance(msg.channel, discord.TextChannel):
    #                     channel_id = msg.channel.id
    #                 else:
    #                     return
    #                 config = self.bot.db['hardcore'][str(CH_SERVER_ID)]['ignore']
    #                 if '*' not in msg.content and channel_id not in config:
    #                     await self.cn_lang_check(msg)
    #         except KeyError:
    #             self.bot.db['forcehardcore'] = []

    # """Spanish server hardcore"""

    @on_message_function()
    async def spanish_server_hardcore(self, msg: hf.RaiMessage):
        if not msg.hardcore:  # this should be set in the lang_check function
            return
        learning_eng = msg.guild.get_role(247021017740869632)
        learning_sp = msg.guild.get_role(297415063302832128)
        if learning_sp in msg.author.roles:
            delete = "english"
        elif learning_eng in msg.author.roles:
            delete = "spanish"
        else:
            eng_native = msg.guild.get_role(243853718758359040)
            oth_native = msg.guild.get_role(247020385730691073)

            if eng_native in msg.author.roles or oth_native in msg.author.roles:
                delete = 'english'
            else:
                delete = 'spanish'

        target, blocked = ("en", "es") if delete == "spanish" else ("es", "en")
        if target == "es" and "holi" in msg.content.casefold():
            await self._record_hardcore_outcome(msg, target, "exempt")
            return
        if msg.detected_lang != blocked:
            outcome = "abstained" if msg.detected_lang is None else "kept"
            await self._record_hardcore_outcome(msg, target, outcome)
            return
        try:
            await msg.delete()
        except discord.NotFound:
            await self._record_hardcore_outcome(msg, target, "delete_raced")
            return
        except (discord.HTTPException, OSError):
            await self._record_hardcore_outcome(msg, target, "delete_failed")
            raise
        await self._record_hardcore_outcome(msg, target, "deleted", detected=blocked)
        if len(msg.content) > 30:
            forced = forced_hardcore_applies(msg, self.bot.db.get('forcehardcore', []))
            await notify_hardcore_deletion(msg, forced=forced, required_lang=target)

    async def _record_hardcore_outcome(
        self, msg: hf.RaiMessage, target: str, outcome: str, *, detected: str | None = None,
    ):
        evaluation = getattr(msg, "hardcore_evaluation", None)
        if evaluation is None:
            return
        deletion = (msg.id, detected) if detected is not None else None
        try:
            await asyncio.to_thread(
                self.hardcore_audit.record, evaluation, target, outcome, deletion=deletion,
            )
        except (OSError, sqlite3.Error):
            logging.warning("Could not record hardcore audit outcome", exc_info=True)

    @on_message_function()
    async def no_filter_hc(self, msg: hf.RaiMessage):
        if msg.channel.id == 193966083886153729:
            jpRole = msg.guild.get_role(196765998706196480)
            enRole = msg.guild.get_role(197100137665921024)
            if jpRole in msg.author.roles and enRole in msg.author.roles:
                return
            ratio = utils.jpenratio(msg.content.casefold())
            nf = "<#193966083886153729>"
            if ratio is None:
                return
            if jpRole in msg.author.roles:
                if ratio < .55:
                    try:
                        await msg.delete()
                        await msg.author.send(f"I've deleted your message from {nf}. In that channel, Japanese "
                                              "people must speak English only. Here is the message I deleted:")

                        await msg.author.send(f"```{msg.content[:1993]}```")
                    except (discord.NotFound, discord.Forbidden):
                        pass
            else:
                if ratio > .45:
                    try:
                        await msg.delete()
                        await msg.author.send(f"I've deleted your message from {nf}. In that channel, you must "
                                              "speak Japanese only. Here is the message I deleted:")
                        await msg.author.send(f"```{msg.content[:1993]}```")
                    except (discord.NotFound, discord.Forbidden):
                        pass

    @on_message_function()
    async def spanish_server_language_switch(self, msg: hf.RaiMessage):
        if not msg.detected_lang:
            return

        if "*" in msg.content or msg.content.startswith(">"):
            return  # exempt messages with "*" and quotes

        ch = self.bot.get_channel(739127911650557993)
        if msg.channel != ch:
            return

        sp_nat_role = msg.guild.get_role(243854128424550401)
        if sp_nat_role in msg.author.roles:
            if msg.detected_lang == 'es':
                try:
                    await msg.delete()
                except (discord.Forbidden, discord.HTTPException):
                    pass

        else:
            if msg.detected_lang == 'en':
                try:
                    await msg.delete()
                except (discord.Forbidden, discord.HTTPException):
                    pass

    @on_message_function()
    async def delete_messages_in_pinned_posts(self, msg: hf.RaiMessage):
        if not msg.channel.category:
            return

        if msg.channel.category.id != 926269985846866010:
            return

        if not isinstance(msg.channel, discord.Thread):
            return

        if not isinstance(msg.channel.parent, discord.ForumChannel):
            return

        if not msg.channel.flags.pinned:
            return

        await msg.get_ctx()
        if not hf.submod_check(msg.ctx):
            await msg.delete()
            try:
                await msg.author.send(msg.content)
                await msg.author.send("Please try to resend the above message in a new post. You can "
                                      "not send messages in the top post.")
            except (discord.Forbidden, discord.HTTPException):
                return

    @on_message_function()
    async def spanish_server_staff_ping_info_request(self, msg: hf.RaiMessage):
        """This module will watch for users who ping Spanish server staff role (642782671109488641) and
        if they didn't include any text with their ping explaining the issue, it will ask them to do so in
        the future."""
        if msg.guild.id != SP_SERVER_ID:
            return  # only watch for pings in the Spanish server
        if "<@&642782671109488641>" not in msg.content:
            return  # only watch for pings to the staff role
        if msg.channel.category.name == "STAFF TEAM":
            return  # exempt staff channels

        # remove the staff ping from the message for the next part
        new_content = msg.content.replace("<@&642782671109488641>", "")

        # if the message without the ping is less than 4 characters, it's likely just a ping with no text
        if len(new_content) < 4:
            await msg.reply("- Thank you for pinging staff. In the future, please also include a description of "
                            "the issue when pinging Staff so moderators who "
                            "arrive into the channel can more quickly understand what is happening.\n"
                            "- Gracias por enviar un ping al staff. En el futuro, por favor, incluye también una "
                            "descripción del problema cuando envíes un ping al "
                            "Staff para que los moderadores que lleguen al canal puedan entender más rápidamente "
                            "lo que está pasando.")

    @on_message_function(allow_message_types=[discord.MessageType.auto_moderation_action])
    async def spanish_server_scam_message_ban(self, msg: hf.RaiMessage):
        """This command will ban users who say common spam messages from hacked accounts in the Spanish server"""
        if msg.channel.id != 808077477703712788:
            return
        if msg.type != discord.MessageType.auto_moderation_action:
            print("not auto moderation action")
            return  # only check for auto moderation actions

        content = msg.embeds[0].description

        # check for spam messages, returns list like ['steamcommunity.com', 'steamcommunity.com', ...]
        # found_bad_url will be True if a steamcommunity.com link is found modified from the real URL
        # example: 50$ gift https://steamrconmmunity.com/s/104291095314
        found_bad_url = False
        url_domains = re.findall(
            r"(?:https?://)?(?:www.)?([\w-]+\.com)", content)
        for domain in url_domains:
            if 0 < LDist(domain, "steamcommunity.com") < 4:
                found_bad_url = True
                break

        # find examples of embedded fake links (these always come with an @everyone ping)
        # example: @everyone steam gift 50$ - [steamcommunity.com/gift-card/pay/50](https://u.to/Qm7iIQ )
        embedded_steam_links = re.search(
            r"\[steamcommunity\.com[\w/=\-]*]\([\w/:.\-]* ?\)", content)
        if embedded_steam_links and "@everyone" in content:
            found_bad_url = True

        ban_reason = scam_ban_reason(content)
        timeout_duration = parse_automod_timeout_duration(msg)

        if not found_bad_url:
            if timeout_duration > timedelta(minutes=5):
                await handle_scam_timeout_followup(self.bot, msg, content, timeout_duration)
            else:
                print(f"no bad url found in {content}")
            return

        # if they've sent more than 4 messages, don't ban them (it could be a mistake)
        recent_messages_count = hf.count_messages(msg.author.id, msg.guild)
        if recent_messages_count > 4 and msg.author.id != 414873201349361664:
            print(f"more than 4 messages: {recent_messages_count}")
            if timeout_duration > timedelta(minutes=5):
                await handle_scam_timeout_followup(self.bot, msg, content, timeout_duration)
            return

        try:
            await msg.author.send(SCAM_APPEAL_INSTRUCTIONS)
        except (discord.Forbidden, discord.HTTPException):
            pass

        incidents_channel = msg.guild.get_channel(808077477703712788)
        await utils.safe_send(incidents_channel, "⚠️ Banning above user / sending instructions for appeal ⚠️")

        try:
            await msg.author.ban(reason=ban_reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            await incidents_channel.send(f"Failed to ban {msg.author} for spam message: `{e}`")
            await incidents_channel.send(f";ban {msg.author.id} Hacked account: {content[:150]}...")
            if timeout_duration > timedelta(minutes=5):
                await handle_scam_timeout_followup(self.bot, msg, content, timeout_duration)

    @on_message_function(time_threshold=10.5, expected_sleep=20)
    async def antispam_check(self, msg: hf.RaiMessage):
        """"""
        if str(msg.guild.id) in self.bot.db['antispam']:
            config = self.bot.db['antispam'][str(msg.guild.id)]
        else:
            return
        if not config['enable']:
            return
        if msg.channel.id in config['ignored']:
            return
        spam_count = 1
        seen_channel_ids = {msg.channel.id}
        matched_messages = [msg]

        def normalize_url(url: str) -> str:
            if not url:
                return ""
            split_url = urllib.parse.urlsplit(url)
            return split_url.path or url

        def message_signature(message: hf.RaiMessage) -> tuple:
            attachments = tuple(
                (
                    getattr(attachment, "id", None),
                    getattr(attachment, "filename", ""),
                    normalize_url(getattr(attachment, "url", "")),
                    normalize_url(getattr(attachment, "proxy_url", "")),
                )
                for attachment in getattr(message, "attachments", [])
            )
            embeds = tuple(
                normalize_url(getattr(embed, "url", ""))
                for embed in getattr(message, "embeds", [])
            )
            return (
                getattr(message.guild, "id", None),
                getattr(message.author, "id", None),
                message.content,
                attachments,
                embeds,
            )

        target_signature = message_signature(msg)

        def check(m):
            return message_signature(m) == target_signature and m.channel.id not in seen_channel_ids

        while spam_count < config['message_threshold']:
            try:
                matched_msg = await self.bot.wait_for('message', timeout=config['time_threshold'], check=check)
            except asyncio.TimeoutError:
                return
            else:
                matched_messages.append(matched_msg)
                if matched_msg.channel.id not in seen_channel_ids:
                    seen_channel_ids.add(matched_msg.channel.id)
                    spam_count += 1

        configured_exempt_roles = config.get('exempt_roles', [])
        if isinstance(configured_exempt_roles, (list, tuple, set)):
            exempt_role_ids = set()
            for role_id in configured_exempt_roles:
                try:
                    exempt_role_ids.add(int(role_id))
                except (TypeError, ValueError):
                    continue
            if any(role.id in exempt_role_ids for role in getattr(msg.author, 'roles', [])):
                return

        exempt_role = msg.guild.get_role(ANTISPAM_EXEMPT_ROLE_ID)
        if exempt_role:
            author_top_role = getattr(msg.author, "top_role", None)
            if author_top_role and author_top_role.position >= exempt_role.position:
                return

        reason = f"Antispam: \nSent the message `{msg.content[:400]}` {config['message_threshold']} " \
            f"times in {config['time_threshold']} seconds."

        action: str = config['action']

        time_ago: timedelta = discord.utils.utcnow() - msg.author.joined_at
        if ban_threshold := config.get('ban_override', 0):
            if time_ago < timedelta(minutes=ban_threshold):
                action = 'ban'
                mins_ago = int(time_ago.total_seconds() / 60)
                reason = reason[:-1] + f" (joined {mins_ago} minutes ago)."

        if msg.guild.id == SP_SERVER_ID:
            incidents_channel = await resolve_spanish_antispam_review_channel(
                self.bot,
                msg.guild,
            )
            if not incidents_channel:
                print(
                    f"Spanish antispam matched user {msg.author.id}, but neither the incidents "
                    "channel nor a configured mod channel was available; no sanction was applied."
                )
                await delete_antispam_messages(matched_messages)
                return

            claim_key = (msg.guild.id, msg.author.id)
            claims = antispam_review_claims(self.bot)
            if claim_key in claims:
                await delete_antispam_messages(matched_messages)
                return

            claim_token = object()
            claims[claim_key] = claim_token
            try:
                view = await create_spanish_antispam_review(
                    self.bot,
                    msg,
                    reason,
                    incidents_channel,
                    claim_key,
                    claim_token,
                )
            except Exception:
                if claims.get(claim_key) is claim_token:
                    del claims[claim_key]
                raise
            finally:
                await delete_antispam_messages(matched_messages)

            delete_config = self.bot.db.get('deletes', {}).get(str(msg.guild.id), {})
            if view and delete_config.get('enable'):
                logger = self.bot.get_cog("Logger")
                message_ids = [
                    message.id for message in matched_messages
                    if message.channel.id not in DELETE_LOG_EXCLUDED_CHANNEL_IDS
                ]
                if logger and message_ids:
                    await add_antispam_delete_log_links(view.message, logger, message_ids)
            return

        if action == 'ban':
            try:
                await msg.author.ban(reason=reason)
            except (discord.Forbidden, discord.HTTPException):
                pass
        elif action == 'kick':
            try:
                await msg.author.kick(reason=reason)
            except (discord.Forbidden, discord.HTTPException):
                pass
        elif action == 'mute':
            # prevents this code from running multiple times if they're spamming fast
            if not hasattr(self.bot, "spammer_mute"):
                self.bot.spammer_mute = []  # a temporary list

            if (spammer_mute_entry := (msg.guild.id, msg.author.id)) in self.bot.spammer_mute:
                try:
                    await msg.delete()
                except (discord.Forbidden, discord.NotFound):
                    pass
                return
            else:
                # will remove at end of function
                self.bot.spammer_mute.append(spammer_mute_entry)

            try:
                # execute the 1h mute command
                await msg.get_ctx()
                msg.ctx.author = msg.guild.me
                mute_command: commands.Command = self.bot.get_command('mute')
                # noinspection PyTypeChecker
                await msg.ctx.invoke(mute_command, args=f"1h {str(msg.author.id)} {reason}")

                # notify in mod channel if it is set
                if str(msg.guild.id) in self.bot.db['mod_channel']:
                    mod_channel = self.bot.get_channel(
                        self.bot.db['mod_channel'][str(msg.ctx.guild.id)])
                    if mod_channel:
                        notice = await utils.safe_send(mod_channel, msg.author.id,
                                                       embed=utils.red_embed(
                                                           f"Muted for 1h: {str(msg.author)} for {reason}\n"
                                                           f"[Jump URL]({msg.jump_url})"))
                        # The spam message is deleted below, so link the mute's modlog entry to this notice.
                        user_modlog = self.bot.db['modlog'].get(str(msg.guild.id), {}).get(str(msg.author.id), [])
                        mute_entry = next((e for e in reversed(user_modlog) if e.get('jump_url') == msg.jump_url), None)
                        if notice and mute_entry:
                            mute_entry['jump_url'] = notice.jump_url

            # skip if something went wrong
            except (discord.Forbidden, discord.HTTPException):
                pass
            finally:
                # remove from temporary list after all actions done
                if spammer_mute_entry in self.bot.spammer_mute:
                    self.bot.spammer_mute.remove(spammer_mute_entry)

        await delete_antispam_messages(matched_messages)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """Check for ⚠️ ℹ️ ❌ reactions to messages in 1335631538716545054"""
        if payload.user_id == self.bot.user.id:
            return
        if payload.channel_id != 1335631538716545054:
            return

        other_language_logging_channel = self.bot.get_channel(
            1335631538716545054)
        if not other_language_logging_channel:
            return

        try:
            msg = await other_language_logging_channel.fetch_message(payload.message_id)
            source_msg_search = re.search(r"by <@!?(\d{17,22})> in (https://discord.com/channels/\d+/(\d+)/(\d+))",
                                          msg.content)
            try:
                channel_id = int(source_msg_search.group(3))
                source_channel = msg.guild.get_channel(channel_id)
                source_msg = await source_channel.fetch_message(int(source_msg_search.group(4)))
            except (AttributeError, ValueError, discord.NotFound):
                return

        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

        if str(payload.emoji) == "⚠️":
            to_send = await self.format_rai_warning(source_msg)
            if to_send:
                await other_language_logging_channel.send(to_send)
        elif str(payload.emoji) == "ℹ️":
            to_send = await self.format_modbot_warning(source_msg)
            if to_send:
                await other_language_logging_channel.send(to_send)
        elif str(payload.emoji) == "❌":
            try:
                await msg.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass

    async def format_rai_warning(self, msg: discord.Message) -> str:
        """Read the content of the message and format a warning to send to the user"""
        acceptable_channel_one = self.bot.get_channel(817074401680818186)
        acceptable_channel_two = self.bot.get_channel(1141761988012290179)
        english = f"Please only use English or Spanish in this server. If you need to use another language, " \
            f"please use {acceptable_channel_one.mention} or {acceptable_channel_two.mention}."
        spanish = f"Por favor, solo usa inglés o español en este servidor. Si necesitas usar otro idioma, " \
            f"por favor usa {acceptable_channel_one.mention} o {acceptable_channel_two.mention}."

        english_native_role = msg.guild.get_role(243853718758359040)
        spanish_native_role = msg.guild.get_role(243854128424550401)
        if english_native_role in msg.author.roles:
            s = f";warn {msg.author.mention} {english}\n"
        elif spanish_native_role in msg.author.roles:
            s = f";warn {msg.author.mention} {spanish}\n"
        else:
            s = f";warn {msg.author.mention}\n- {english}\n- {spanish}\n"

        for line in msg.content.split('\n'):
            s += "> " + line + '\n'

        s += msg.jump_url

        return s

    async def format_modbot_warning(self, msg: discord.Message) -> str:
        """Read the content of the message and format a friendlier modbot warning to send to the channel.
        Modbot warning will be sent to the channel instead of the user (syntax: "_send channel_id msg")."""
        acceptable_channel_one = self.bot.get_channel(817074401680818186)
        acceptable_channel_two = self.bot.get_channel(1141761988012290179)
        if not acceptable_channel_one or not acceptable_channel_two:
            raise Exception("The channels in this command have become invalid, fix this command.")
        english = f"Please only use English or Spanish in this server. If you need to use another language, " \
            f"please use {acceptable_channel_one.mention} or {acceptable_channel_two.mention}."
        spanish = f"Por favor, solo usa inglés o español en este servidor. Si necesitas usar otro idioma, " \
            f"por favor usa {acceptable_channel_one.mention} o {acceptable_channel_two.mention}."

        return f"_send {msg.channel.id} ℹ️\n- {english}\n- {spanish}"

    @on_message_function()
    async def translate_other_lang_channel(self, msg: hf.RaiMessage):
        """Translate messages in other_languages channel in Spanish server"""
        other_languages_channel = self.bot.get_channel(817074401680818186)
        other_languages_forum = self.bot.get_channel(1141761988012290179)
        other_language_log_channel = self.bot.get_channel(1351961859070103637)
        if isinstance(msg.channel, discord.Thread):
            if msg.channel.parent != other_languages_forum:
                return
        elif msg.channel != other_languages_channel:
            return
        content = utils.rem_emoji_url(msg.content).strip()
        if not content:
            return
        if not other_language_log_channel:
            return

        # don't log for staff who can see the channel (because it'll ping them)
        assert type(msg.author) == discord.Member
        is_staff_member = other_language_log_channel.permissions_for(
            msg.author).read_messages

        try:
            translated = await utils.asyncio_task(translate_text, content, 'en')
            if not translated:
                return
            eng_dist = LDist(re.sub(r'\W', '', translated),
                             re.sub(r'\W', '', content))
            if eng_dist < 3:
                return
            translated_2 = await utils.asyncio_task(translate_text, content, 'es')
        except (gaierror, requests.exceptions.RequestException, ValueError):
            return
        if not translated_2:
            return
        if LDist(re.sub(r'\W', '', translated_2),
                 re.sub(r'\W', '', content)) < 3:
            return
        s = (f"{msg.author.mention if not is_staff_member else msg.author.name} "
             f"in {msg.jump_url}\n")
        nl = '\n'  # python 3.10 does not allow backslahes in f-strings
        s += f"> {content.replace(nl, f'{nl}> ')}\n"
        s += f"> {translated.replace(nl, f'{nl}> ')}"
        try:
            for segment in utils.split_text_into_segments(s, 2000):
                await other_language_log_channel.send(segment)
        except discord.Forbidden:
            pass
        
    async def _get_selfmute_expiry_for_member(
        self,
        member: discord.Member,
    ) -> Optional[datetime]:
        """Return the datetime when this member's self-mute/timeout expires, or None."""
        guild_id = str(member.guild.id)
        user_id = str(member.id)

        # 1) Check Rai's selfmute DB
        try:
            guild_cfg = self.bot.db['selfmute'][guild_id]
            user_cfg = guild_cfg.get(user_id)
            
            # confirm user is actually muted currently
            if not member.is_timed_out():
                del user_cfg  # remove selfmute entry if not muted
                return
            
            if user_cfg:
                unmute_time = user_cfg.get('time')
                if isinstance(unmute_time, int):
                    # stored as unix timestamp
                    return datetime.fromtimestamp(
                        unmute_time, tz=timezone.utc
                    )
                else:
                    # stored as string timestamp (older format)
                        return datetime.strptime(
                            unmute_time, "%Y/%m/%d %H:%M UTC"
                        ).replace(tzinfo=timezone.utc)
        except KeyError:
            # guild or selfmute entry missing
            pass
        except Exception:
            # be defensive, don't crash on bad data
            pass

        return None

    @on_message_function()
    async def selfmute_mention_notifier(self, msg: hf.RaiMessage):
        """
        If someone mentions a self-muted user, notify in-channel that the user is self-muted
        and when their self-mute/timeout expires.
        """
        # Only in guilds
        if not msg.guild or msg.author.bot:
            return
        
        # Only in certain guilds
        if msg.guild.id not in [JP_SERVER_ID, SP_SERVER_ID, CH_SERVER_ID]:
            return

        # Collect unique mentioned members
        mentioned_members: set[discord.Member | discord.User] = set(msg.mentions)
        if not mentioned_members:
            return

        now = discord.utils.utcnow()

        for mentioned in mentioned_members:
            if not isinstance(mentioned, discord.Member):
                return
            
            expiry = await self._get_selfmute_expiry_for_member(mentioned)
            if not expiry:
                continue  # not self-muted / no timeout

            # If somehow expiry is in the past, skip
            if expiry <= now:
                continue

            # Format as Discord timestamp so it shows both absolute and relative time
            ts = int(expiry.timestamp())
            # Example: "expires at <t:...> (<t:...:R>)"
            text = (
                f"{mentioned.mention} is currently self-muted and may not respond. "
                f"Their self-mute expires at <t:{ts}> (<t:{ts}:R>)."
            )

            try:
                await utils.safe_reply(msg, text, mention_author=False,
                                      allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                # If we can't speak in channel, just fail silently
                pass


async def setup(bot):
    await bot.add_cog(Message(bot))
