import contextlib
import importlib
import json
import logging
from datetime import timedelta
import os
import asyncio
import re
from typing import Optional
from inspect import cleandoc
from random import choice
from collections import Counter, defaultdict
from dateparser import parse

import discord
from discord.ext import commands, tasks
from discord import app_commands
from Levenshtein import distance as l_dist

from cogs.utils.helper_functions import format_interval

from cogs.utils.BotUtils import bot_utils as utils
from .utils import helper_functions as hf
from .utils import ciri
from .utils.blacklist import (
    BANS_CHANNEL_ID, BLACKLIST_CHANNEL_ID, VOTE_CUSTOM_ID, VOTES_REQUIRED,
    entry_user_id, set_vote_status, vote_view,
)
from .utils.hardcore import (
    SP_HARDCORE_ROLE_ID,
    SP_HARDCORE_ROLE_IDS,
    SP_NIGHTMARE_HARDCORE_ROLE_ID,
    SP_SUPER_HARDCORE_ROLE_ID,
    SP_ULTRA_HARDCORE_ROLE_ID,
)
from .utils import role_members

dir_path = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

MODCHAT_SERVER_ID = 257984339025985546
JP_SERVER_ID = 189571157446492161
SP_SERVER_ID = 243838819743432704
CH_SERVER_ID = 266695661670367232
CL_SERVER_ID = 320439136236601344
RY_SERVER_ID = 275146036178059265
FEDE_TESTER_SERVER_ID = 941155953682821201
FRENCH_SERVER_ID = 254463427949494292
DM_MODBOT_ID = 713245294657273856
SP_TRIAL_STAFF_ROLE_ID = 591745589054668817
SP_SERVER_STAFF_ROLE_ID = 258819531193974784
SP_HARDCORE_STAFF_ROLE_IDS = frozenset({
    SP_TRIAL_STAFF_ROLE_ID,
    SP_SERVER_STAFF_ROLE_ID,
})

ENG_ROLE = {
    266695661670367232: 266778623631949826,  # C-E Learning English Role
    320439136236601344: 474825178204078081  # r/CL Learning English Role
}
RYRY_RAI_BOT_ID = 270366726737231884
BLACKLIST_RESIDENCY_REQUIRED = "Claim residency in a server you moderate with `;gbl residency` before voting."


def hardcore_staff_check(ctx: commands.Context) -> bool:
    """Allow admins everywhere and Spanish Trial/Server Staff for HC overrides."""
    if not ctx.guild:
        return False
    if hf.admin_check(ctx):
        return True
    if ctx.guild.id != SP_SERVER_ID:
        return False

    author_role_ids = {role.id for role in getattr(ctx.author, "roles", ())}
    return bool(author_role_ids & SP_HARDCORE_STAFF_ROLE_IDS)


def doneq_check(ctx):
    if not ctx.guild:
        return False
    if ctx.guild.id not in [JP_SERVER_ID, SP_SERVER_ID]:
        return False
    if not isinstance(ctx.channel, discord.Thread):
        return False
    if not isinstance(ctx.channel.parent, discord.ForumChannel):
        return False
    return True


def done_check(ctx):
    if not isinstance(ctx.channel, discord.Thread):
        return False
    if not isinstance(ctx.channel.parent, discord.ForumChannel):
        return False
    return ctx.author.id == ctx.channel.owner_id or bool(hf.helper_check(ctx))


def fe_check(ctx):
    """Checks if a user has the correct combination of roles for the fe() command"""
    if not ctx.guild:
        return False
    if ctx.guild.id != JP_SERVER_ID:
        return False
    role_ids = [role.id for role in ctx.author.roles]
    lower_fluent_english = 241997079168155649
    native_japanese = 196765998706196480
    fluent_japanese = 270391106955509770
    if native_japanese in role_ids and lower_fluent_english in role_ids:
        return True
    if fluent_japanese in role_ids and lower_fluent_english in role_ids:
        return True
    return False


def blacklist_check():
    async def pred(ctx) -> bool:
        if not ctx.guild:
            return False
        modchat = ctx.bot.get_guild(MODCHAT_SERVER_ID)
        if not modchat:
            return False
        if ctx.author in modchat.members:
            if ctx.guild.id == MODCHAT_SERVER_ID or hf.admin_check(ctx):
                return True
        return False
    
    return commands.check(pred)


class HardcoreConfirmView(discord.ui.View):
    """Confirmation view for enabling percentage-gated hardcore mode."""

    def __init__(self, author: discord.Member, threshold: int, target_lang: str):
        super().__init__(timeout=60)
        self.author = author
        self.threshold = threshold
        self.target_lang = target_lang
        self.confirmed = False
        self.message: Optional[discord.Message] = None

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(content="Confirmation timed out.", view=self)
            except discord.HTTPException:
                pass

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user == self.author:
            return True
        await interaction.response.send_message(
            "Only the person who invoked this command can interact with this.",
            ephemeral=True
        )
        return False

    @discord.ui.button(label="Enable Hardcore", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = True
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = False
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content="Cancelled.", view=self)
        self.stop()


SP_GENERAL_CHANNEL_ID = 296491080881537024
SP_BOT_CHANNEL_ID = 247135634265735168
HARDCORE_AGREE_CUSTOM_ID = 'rai:hc:agree'
HARDCORE_AGREEMENT_SECONDS = 48 * 60 * 60


def hardcore_agreement_view():
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label='I agree / Acepto', style=discord.ButtonStyle.success,
                                    custom_id=HARDCORE_AGREE_CUSTOM_ID))
    # on_interaction handles this custom ID. Keep this view out of discord.py's per-message store.
    view.stop()
    return view


HARDCORE_AGREEMENT_TEXT = (
    "With the Hardcore role, I delete your messages that are not in the language you are learning. "
    "It starts after you press **I agree**. If you do not press it within 48 hours, I will remove the role. "
    "You can turn Hardcore off at any time with `;hc`.\n\n"
    "Con el rol de Hardcore, borro tus mensajes que no están en el idioma que estás aprendiendo. "
    "Empieza después de que pulses **Acepto**. Si no lo pulsas en 48 horas, te quitaré el rol. "
    "Puedes desactivar Hardcore cuando quieras con `;hc`."
)


def hardcore_agreement_expired_text() -> str:
    return (
        "You did not press **I agree** in 48 hours, so I removed the Hardcore role. "
        f"To get it again, choose it in Channels & Roles or type `;hc` in <#{SP_BOT_CHANNEL_ID}>.\n"
        "No pulsaste **Acepto** en 48 horas, así que te quité el rol de Hardcore. "
        f"Para tenerlo otra vez, elígelo en Canales y roles o escribe `;hc` en <#{SP_BOT_CHANNEL_ID}>."
    )


class General(commands.Cog):
    """My custom cog that does stuff!"""

    def __init__(self, bot):
        self.bot = bot
        self.ignored_characters = []
        self.blacklist_lock = asyncio.Lock()
        self.hardcore_agreement_lock = asyncio.Lock()

    async def cog_load(self):
        self.expire_hardcore_agreements.start()

    async def cog_unload(self):
        self.expire_hardcore_agreements.cancel()

    def hardcore_agreement_config(self) -> dict:
        return self.bot.db['hardcore'].setdefault(str(SP_SERVER_ID), {})

    async def hardcore_agreement_thread(self, guild: discord.Guild) -> discord.Thread:
        """Return the one private, locked thread in #general where new Hardcore members agree."""
        config = self.hardcore_agreement_config()
        thread = None
        if thread_id := config.get('agreement_thread'):
            try:
                thread = guild.get_thread(thread_id) or await guild.fetch_channel(thread_id)
            except discord.NotFound:
                pass
        if thread is None:
            thread = await guild.get_channel(SP_GENERAL_CHANNEL_ID).create_thread(
                name='Hardcore', type=discord.ChannelType.private_thread, invitable=False,
                auto_archive_duration=10080)
            config['agreement_thread'] = thread.id
        if thread.archived or not thread.locked:
            # Locking keeps the thread read-only for members. It auto-archives after a quiet week.
            await thread.edit(archived=False, locked=True)
        return thread

    async def start_hardcore_agreement(self, member: discord.Member):
        config = self.hardcore_agreement_config()
        pending = config.setdefault('agreement_pending', {})
        # Claim the entry before any await so a second role update can't open a duplicate.
        pending[str(member.id)] = int(discord.utils.utcnow().timestamp()) + HARDCORE_AGREEMENT_SECONDS
        try:
            async with self.hardcore_agreement_lock:
                thread = await self.hardcore_agreement_thread(member.guild)
                await thread.add_user(member)
                # Discord's "added to the thread" notices can't be deleted, so repost the explanation below them.
                if message_id := config.get('agreement_message'):
                    with contextlib.suppress(discord.NotFound):
                        await thread.get_partial_message(message_id).delete()
                message = await thread.send(HARDCORE_AGREEMENT_TEXT, view=hardcore_agreement_view())
                config['agreement_message'] = message.id
            # The ping only draws them to the thread, so it goes away again.
            await thread.send(f"{member.mention} ⬆️", delete_after=60)
        except BaseException:
            # Without the thread they could never agree, so Hardcore keeps working as before.
            pending.pop(str(member.id), None)
            raise

    async def finish_hardcore_agreement(self, guild: discord.Guild, user_id: int, *, agreed: bool):
        """Record an agreement if given, and take the member out of the agreement thread."""
        config = self.hardcore_agreement_config()
        if agreed:
            config.setdefault('agreement_done', {})[str(user_id)] = int(discord.utils.utcnow().timestamp())
        if config.get('agreement_pending', {}).pop(str(user_id), None) is None:
            return
        thread = await self.hardcore_agreement_thread(guild)
        with contextlib.suppress(discord.NotFound):
            await thread.remove_user(discord.Object(user_id))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if after.guild.id != SP_SERVER_ID or after.pending:
            return
        # Onboarding can add the role before rules screening ends, so count that as a new role.
        had = not before.pending and any(role.id in SP_HARDCORE_ROLE_IDS for role in before.roles)
        has = any(role.id in SP_HARDCORE_ROLE_IDS for role in after.roles)
        config = self.hardcore_agreement_config()
        user_id = str(after.id)
        pending = user_id in config.get('agreement_pending', {})
        if has and not had and not pending and user_id not in config.get('agreement_done', {}):
            await self.start_hardcore_agreement(after)
        elif not has and pending:
            await self.finish_hardcore_agreement(after.guild, after.id, agreed=False)

    async def hardcore_agree(self, interaction: discord.Interaction):
        if str(interaction.user.id) not in self.hardcore_agreement_config().get('agreement_pending', {}):
            await interaction.response.send_message("You don't need to press this.\nNo necesitas pulsar esto.",
                                                    ephemeral=True)
            return
        await interaction.response.send_message("Hardcore is on now.\nHardcore ya está activado.", ephemeral=True)
        await self.finish_hardcore_agreement(interaction.guild, interaction.user.id, agreed=True)

    @tasks.loop(minutes=10)
    async def expire_hardcore_agreements(self):
        guild = self.bot.get_guild(SP_SERVER_ID)
        if not guild:
            return
        now = discord.utils.utcnow().timestamp()
        for user_id, expires in list(self.hardcore_agreement_config().get('agreement_pending', {}).items()):
            if expires > now:
                continue
            try:
                await self.finish_hardcore_agreement(guild, int(user_id), agreed=False)
                member = guild.get_member(int(user_id))
                if member is None:
                    continue
                await member.remove_roles(*[role for role in member.roles if role.id in SP_HARDCORE_ROLE_IDS])
                try:
                    await utils.safe_send(member, hardcore_agreement_expired_text())
                except discord.Forbidden:
                    await utils.safe_send(guild.get_channel(SP_BOT_CHANNEL_ID),
                                          f"{member.mention} {hardcore_agreement_expired_text()}")
            except discord.HTTPException:
                # An unhandled error would stop this loop for everyone else.
                logging.warning("Could not expire Hardcore agreement for %s", user_id, exc_info=True)

    @commands.command(hidden=True)
    @commands.bot_has_permissions(send_messages=True)
    async def help(self, ctx, *, arg=''):
        # If both a and b return True for a command, then it can run
        async def check_command(command):
            try:
                # Check permissions of command
                a = await command.can_run(ctx)
            except commands.BotMissingPermissions:
                # Bot lacks some permission required to do a command
                a = False
            except commands.CheckFailure:
                # A check attached to the command failed
                a = False
            if hasattr(command, "hidden"):
                # Hidden commands do not appear in help dialog
                b = not command.hidden
            else:
                # Slash commands don't have the attribute "hidden"
                # I've decided they shouldn't appear in the help dialog
                # since they're not a prefix command
                b = False
            return a and b

        def find_command_case_insensitive(name: str):
            lowered = name.casefold()
            direct_match = self.bot.get_command(name)
            if direct_match:
                return direct_match

            for command in self.bot.walk_commands():
                qualified_names = {
                    command.qualified_name.casefold(),
                    command.name.casefold(),
                    *(alias.casefold() for alias in command.aliases),
                }
                if lowered in qualified_names:
                    return command
            return None

        def find_cog_case_insensitive(name: str):
            lowered = name.casefold()
            direct_match = self.bot.get_cog(name)
            if direct_match:
                return direct_match

            for cog_name, cog in self.bot.cogs.items():
                if cog_name.casefold() == lowered:
                    return cog
            return None

        if arg:  # user wants help on a specific command/cog
            requested = find_command_case_insensitive(arg)
            which = 'command'
            if not requested:
                requested = find_cog_case_insensitive(arg)
                which = 'cog'
            if not requested:
                await utils.safe_send(ctx, "I was unable to find the command or command module you requested.")
                return
            if which == 'command':
                message = f"**;{requested.qualified_name}**\n"
                if requested.aliases:
                    message += f"Aliases: `{'`, `'.join(requested.aliases)}`\n"
                if isinstance(requested, commands.Group):
                    usable_commands = sorted([c.name for c in requested.commands if await check_command(c)])
                    if usable_commands:
                        message += f"Subcommands: `{'`, `'.join(usable_commands)}`\n" \
                            f"Use subcommands by chaining with the command group name. For example, " \
                            f"`;{requested.name} {usable_commands[0]}`\n"

                message += '\n'
                if requested.help:
                    message += requested.help
                emb = utils.green_embed(cleandoc(message))
                await utils.safe_send(ctx, embed=emb)

            else:  # requested a cog
                message = f"**;{requested.qualified_name}**\n"
                c_list = sorted([c.name for c in requested.get_commands() if await check_command(c)])
                if c_list:
                    message += f"Commands: `{'`, `'.join(c_list)}`\n\n"
                else:
                    message += '\n\n'
                message += requested.description
                emb = utils.green_embed(cleandoc(message))
                await utils.safe_send(ctx, embed=emb)

        else:  # user wants to see full command list
            cmd_dict = {}
            help_msg = "Type `;help <command>` for more info on any command or category. " \
                       "For (subcommands), chain with the parent command.\n\n"
            for cog in self.bot.cogs:
                cmd_dict[cog] = []
                for command in self.bot.cogs[cog].get_commands():
                    if await check_command(command):
                        if isinstance(command, commands.Group):
                            to_append = [command.name, [c.name for c in command.commands if await check_command(c)]]
                            if to_append[1]:
                                cmd_dict[cog].append(
                                    f"`{to_append[0]}` (`{'`, `'.join(sorted(to_append[1]))}`)")
                            else:
                                cmd_dict[cog].append(f"`{to_append[0]}`")
                        else:
                            cmd_dict[cog].append(f"`{command.name}`")

            for cog in sorted([name for name in cmd_dict]):
                to_add = ""
                if cmd_dict[cog]:
                    to_add += f"__**{cog}**__  {', '.join(sorted(cmd_dict[cog]))}\n"
                if len(help_msg + to_add) <= 2000:
                    help_msg += to_add
                else:
                    await utils.safe_send(ctx, help_msg)
                    help_msg = to_add

            await utils.safe_send(ctx, help_msg)

    @commands.command()
    async def report(self, ctx: commands.Context):
        """Redirect users from the legacy report flow to DMModbot."""
        await ctx.send(f"If you're using this, please DM <@{DM_MODBOT_ID}> instead (DMModbot).")

    @commands.command()
    @commands.check(fe_check)
    async def fe(self, ctx):
        """If you have both fluent English and native or fluent Japanese tags, type this command
        to swap out the color in your name between blue and green."""
        upper_fluent_english = ctx.guild.get_role(820133363700596756)

        if upper_fluent_english in ctx.author.roles:
            try:
                await ctx.author.remove_roles(upper_fluent_english)
            except (discord.Forbidden, discord.HTTPException):
                await utils.safe_send(ctx, "There has been an error, please try again.")
                return

        else:
            try:
                await ctx.author.add_roles(upper_fluent_english)
            except (discord.Forbidden, discord.HTTPException):
                await utils.safe_send(ctx, "There has been an error, please try again.")
                return

        await ctx.message.add_reaction('✅')

    @commands.command()
    async def topic(self, ctx):
        """Provides a random conversation topic.
        Hint: make sure you also answer "why". Challenge your friends on their answers.
        If you disagree with their answer, talk it out."""
        path = f"{dir_path}/cogs/utils/conversation_topics.txt"
        if ctx.guild:
            if ctx.guild.id == FRENCH_SERVER_ID:
                path = f"{dir_path}/cogs/utils/french_conversation_topics.txt"

        topics = [line.rstrip('\n')
                  for line in open(path, 'r', encoding='utf8')]
        topic = choice(topics)
        while topic.startswith('#'):
            topic = choice(topics)

        color = discord.Color.random()  # random color
        idx = str(topics.index(topic))  # number in the list of topics

        if 'topics' not in self.bot.db:
            self.bot.db['topics'] = {}

        description = f"__Topic {idx}/{len(topics)}__\n" \
            f"**{topic}**"

        config = {}
        if ctx.guild:
            config: dict = self.bot.db['topics'].setdefault(
                str(ctx.guild.id), {})
            last_occurence: str = config.get(idx, {}).get('jump_url', '')
            number_of_times: int = config.get(idx, {}).get('number', 0)

            if last_occurence:
                if number_of_times > 1:
                    s = 's'
                else:
                    s = ''

                description += f"\n[`(chosen {number_of_times} time{s}, last time here)`]({last_occurence})"

        try:
            sent_msg = await utils.safe_send(ctx, embed=discord.Embed(description=description, color=color))
            if config:
                config[idx] = {'number': config.get(idx, {}).get('number', 0) + 1,
                               'jump_url': sent_msg.jump_url}
        except discord.Forbidden:
            pass

    @commands.command()
    @commands.guild_only()
    async def inrole(self, ctx, *, role_name):
        """List users in a role by their activity over the last 30 days. Add `--count` for the member total."""
        count_only = "--count" in role_name
        role_name = role_name.replace("--count", "").strip()
        role: Optional[discord.Role] = None
        if role_name:
            role_mention_match = re.fullmatch(r"<@&(\d+)>", role_name)
            if role_mention_match:
                role = ctx.guild.get_role(int(role_mention_match.group(1)))
            elif role_name.isdigit():
                role = ctx.guild.get_role(int(role_name))
        if not role:
            role_query = role_name.casefold()
            role = discord.utils.find(
                lambda i: i.name.casefold() == role_query, ctx.guild.roles)
            if not role and role_query:
                for i in ctx.guild.roles:
                    if i.name.casefold().startswith(role_query):
                        role = i
                        break
        if not role:
            await utils.safe_send(ctx, "I couldn't find the role you specified.")
            return
        members = role.members
        if count_only:
            await utils.safe_send(ctx, f"**{role.name}** has **{len(members)}** members.")
            return

        stats = self.bot.stats.get(str(ctx.guild.id), {})
        counts = role_members.recent_role_counts(members, stats)
        view = role_members.RoleMembersView(role.name, members, counts, ctx.author)
        view.message = await utils.safe_send(ctx, embed=view.embeds[0], view=view if view.children else None)

    @commands.group(aliases=['hc'], invoke_without_command=True)
    @commands.guild_only()
    @commands.check(lambda ctx: ctx.guild.id in [SP_SERVER_ID, CH_SERVER_ID, CL_SERVER_ID] if ctx.guild else False)
    async def hardcore(self, ctx: commands.Context, threshold: int = 0):
        """Adds/removes the hardcore role from you.

        On the Spanish server, you can optionally specify a percentage threshold (e.g. `;hc 50`)
        to lock yourself in until you reach that percentage of messages in your target language.
        Once locked in, you cannot remove hardcore until you meet the threshold."""
        if ctx.guild.id == SP_SERVER_ID:
            await self.hardcore_spanish_serv(ctx, threshold)
        else:
            await self.hardcore_other_serv(ctx)

    async def hardcore_spanish_serv(self, ctx: commands.Context, new_threshold: int = 0):
        hardcore_role = ctx.guild.get_role(SP_HARDCORE_ROLE_ID)
        super_hardcore_role = ctx.guild.get_role(SP_SUPER_HARDCORE_ROLE_ID)
        ultra_hardcore_role = ctx.guild.get_role(SP_ULTRA_HARDCORE_ROLE_ID)
        nightmare_hardcore_role = ctx.guild.get_role(SP_NIGHTMARE_HARDCORE_ROLE_ID)
        learning_eng = ctx.guild.get_role(247021017740869632)
        learning_sp = ctx.guild.get_role(297415063302832128)

        if learning_eng not in ctx.author.roles and learning_sp not in ctx.author.roles:
            await utils.safe_send(ctx, "You need to have a learning role to use this command.")
            return
        elif learning_eng in ctx.author.roles and learning_sp in ctx.author.roles:
            await utils.safe_send(ctx, "You have both learning roles. "
                                       "Please remove one before using this command.")
            return

        # Determine target language from learning role (roles already fetched above)
        if learning_sp in ctx.author.roles:
            target_lang = 'es'
        else:
            target_lang = 'en'
        lang_name = {'es': 'Spanish', 'en': 'English'}.get(target_lang, target_lang)

        # check if user currently has hardcore
        hc_config: dict = self.bot.db['hardcore'].setdefault(str(SP_SERVER_ID), {})
        users_config: dict = hc_config.setdefault('users', {})
        current_user_config: dict = users_config.get(str(ctx.author.id), {})

        all_roles = [hardcore_role, super_hardcore_role, ultra_hardcore_role, nightmare_hardcore_role]
        currently_has_hardcore = False
        current_role = None
        for r in all_roles:
            if r in ctx.author.roles:
                currently_has_hardcore = True
                current_role = r
                break

        # current user threshold
        current_threshold = current_user_config.get('threshold', 0)

        # user is trying to set a threshold, check if it's a valid value
        if new_threshold:
            # Validate threshold
            if not (0 < new_threshold <= 100):
                await utils.safe_send(ctx, "Please provide a threshold between 1 and 100.")
                return

            # Block lowering an existing threshold
            if new_threshold <= current_threshold:
                await utils.safe_send(
                    ctx,
                    f"You're already locked at **{current_threshold}%**. "
                    f"You can only raise your threshold, not lower it."
                )
                return

            # Check if user already meets the threshold
            current_pct = hf.get_language_percentage(ctx.author.id, ctx.guild, target_lang) or 0
            already_past = (current_pct) >= new_threshold

            if already_past:
                message = (
                    f"You already have **{current_pct}%** in **{lang_name}** "
                    f"(requested threshold: {new_threshold}%), so hardcore would have no lock-in effect. "
                    f"Enable anyway?"
                )
            else:
                message = (
                    f"You are about to enable hardcore mode locked to **{new_threshold}%** "
                    f"in **{lang_name}**. You will **not** be able to remove it until "
                    f"you reach that percentage. Mods cannot help you remove it either. "
                    f"Are you sure?"
                )
                if new_threshold == 100:
                    message += ("\n-# Note: A 100% threshold is effectively impossible, "
                                "so this will be a permanent lock.")

            view = HardcoreConfirmView(ctx.author, new_threshold, target_lang)
            view.message = await utils.safe_send(ctx, message, view=view)
            await view.wait()

            if not view.confirmed:
                return

        # Threshold is a valid integer value
        if new_threshold < 50:
            role = hardcore_role  # give this role also when no threshold is set
        elif 50 <= new_threshold < 90:
            role = super_hardcore_role
        else:
            role = ultra_hardcore_role

        # User has hardcore mode with no threshold set: simply remove the role
        if currently_has_hardcore and not current_threshold and not new_threshold:
            users_config.pop(str(ctx.author.id), None)
            for r in all_roles:
                if r in ctx.author.roles:
                    await ctx.author.remove_roles(r)
            try:
                await utils.safe_send(ctx, "I've removed hardcore from you.")
            except discord.Forbidden:
                pass
            return

        # User with threshold is removing their own hardcore (check if they reached their goal)
        elif currently_has_hardcore and current_threshold and not new_threshold:
            target_lang = current_user_config['target_lang']
            lang_name = {'es': 'Spanish', 'en': 'English'}.get(target_lang, target_lang)
            current_pct = hf.get_language_percentage(ctx.author.id, ctx.guild, target_lang) or 0

            if current_pct < current_threshold:
                await utils.safe_send(
                    ctx,
                    f"You can't remove hardcore yet. You need **{current_threshold}%** in "
                    f"**{lang_name}** but you're currently at **{current_pct}%**."
                )
            else:
                # Met the threshold — allow removal and clean up
                await ctx.author.remove_roles(current_role)
                await utils.safe_send(
                    ctx,
                    f"Congrats on reaching your goal of **{current_threshold}%**! "
                    f"Your current level is **{current_pct}%** in **{lang_name}**. "
                    f"I've removed hardcore from you."
                )
                users_config.pop(str(ctx.author.id), None)
            return

        # User is trying to raise their current threshold / set a new threshold
        elif new_threshold:
            await self.finish_hardcore_agreement(ctx.guild, ctx.author.id, agreed=True)
            users_config[str(ctx.author.id)] = {
                'threshold': new_threshold,
                'target_lang': target_lang
            }

            if role != current_role:
                if current_role:
                    await ctx.author.remove_roles(current_role)
                await ctx.author.add_roles(role)

            await utils.safe_send(
                ctx,
                f"Hardcore enabled! You must reach **{new_threshold}%** in "
                f"**{lang_name}** before you can remove it. During this time, you can only speak in {lang_name}."
            )
            return

        # User is just adding simple hardcore (no threshold): add the role simply
        else:
            await self.finish_hardcore_agreement(ctx.guild, ctx.author.id, agreed=True)
            users_config.pop(str(ctx.author.id), None)
            await ctx.author.add_roles(role)
            await utils.safe_send(
                ctx,
                f"I've added hardcore to you. You can now only speak in {lang_name}. Type `;hc` again to "
                f"remove this. You can also set a percentage goal for yourself by typing something like `;hc 30`."
            )
            return

    async def hardcore_other_serv(self, ctx: commands.Context):
        role = ctx.guild.get_role(self.bot.db['hardcore'][str(ctx.guild.id)]['role'])

        if role in ctx.author.roles:
            # User wants to REMOVE hardcore
            await ctx.author.remove_roles(role)
            try:
                await utils.safe_send(ctx, "I've removed hardcore from you.")
            except discord.Forbidden:
                pass
        else:
            # User wants to add hardcore role
            await ctx.author.add_roles(role)
            await utils.safe_send(
                ctx,
                "I've added hardcore to you. You can only speak in the language you're learning."
            )

    @commands.command(aliases=['forcehardcore', 'forcedhardcore'])
    @commands.guild_only()
    @commands.check(lambda ctx: ctx.guild.id in [CH_SERVER_ID, CL_SERVER_ID] if ctx.guild else False)
    @commands.bot_has_permissions(manage_messages=True)
    @hf.is_admin()
    async def force_hardcore(self, ctx):
        try:
            if ctx.channel.id in self.bot.db['forcehardcore']:
                self.bot.db['forcehardcore'].remove(ctx.channel.id)
                await utils.safe_send(ctx, f"Removed {ctx.channel.name} from list of channels for forced hardcore mode")
            else:
                self.bot.db['forcehardcore'].append(ctx.channel.id)
                await utils.safe_send(ctx, f"Added {ctx.channel.name} to list of channels for forced hardcore mode")
        except KeyError:
            self.bot.db['forcehardcore'] = [ctx.channel.id]
            await utils.safe_send(ctx, f"Created forced hardcore mode config; "
                                  f"added {ctx.channel.name} to list of channels for forced hardcore mode")

    @hardcore.command(name="remove")
    @commands.guild_only()
    @commands.check(hardcore_staff_check)
    async def hardcore_remove(self, ctx: commands.Context, member: discord.Member):
        """Admin override to forcibly remove hardcore from a user and clear any threshold lock."""
        if ctx.guild.id == SP_SERVER_ID:
            all_roles = [ctx.guild.get_role(r) for r in SP_HARDCORE_ROLE_IDS]
            member_hc_roles = [r for r in all_roles if r and r in member.roles]
            if not member_hc_roles:
                await utils.safe_send(ctx, f"{member.mention} doesn't have any hardcore role.")
                return
        else:
            role = ctx.guild.get_role(self.bot.db['hardcore'][str(ctx.guild.id)]['role'])
            if role not in member.roles:
                await utils.safe_send(ctx, f"{member.mention} doesn't have the hardcore role.")
                return
            member_hc_roles = [role]

        if ctx.author == member:
            await utils.safe_send(ctx, "You cannot use this command on yourself, silly. "
                                       "Get someone else to do it for you.")
            return

        await member.remove_roles(*member_hc_roles)

        guild_id = str(ctx.guild.id)
        user_id = str(member.id)
        self.bot.db['hardcore'].get(guild_id, {}).get('users', {}).pop(user_id, None)

        await utils.safe_send(ctx, f"Removed hardcore from {member.mention} and cleared any threshold lock.")
        try:
            await member.send(
                f"A moderator in **{ctx.guild.name}** has removed your hardcore role and cleared your threshold lock."
            )
        except discord.Forbidden:
            pass

    @hardcore.command(name="ignore")
    @hf.is_admin()
    async def hardcore_ignore(self, ctx, channel = None):
        """Ignores a channel for hardcore mode."""
        if str(ctx.guild.id) in self.bot.db['hardcore']:
            config = self.bot.db['hardcore'][str(ctx.guild.id)]
            config.setdefault('ignore', [])
        else:
            return

        # get channel ID if specified
        if channel:
            channel_id_match = re.match(r'<?#?(\d+)>?', channel)
            channel_id = int(channel_id_match.group(1)) if channel_id_match else None
        else:
            channel_id = ctx.channel.id
        channel = self.bot.get_channel(channel_id)

        if not channel:
            await utils.safe_reply(ctx, "I couldn't find the channel you specified.")
            return

        if channel_id not in config['ignore']:
            config['ignore'].append(channel_id)
            await utils.safe_reply(ctx, f"Added {channel.name} to list of ignored channels for hardcore mode")
        else:
            config['ignore'].remove(channel_id)
            await utils.safe_reply(ctx, f"Removed {channel.name} from list of ignored channels for hardcore mode")

    @hardcore.command(name="list")
    @commands.check(hardcore_staff_check)
    async def list_channels(self, ctx):
        """Lists the channels in hardcore mode."""
        channels = []
        try:
            ignore_list = self.bot.db['hardcore'][str(ctx.guild.id)]['ignore']
            to_remove = []
            for channel_id in ignore_list:
                channel = self.bot.get_channel(int(channel_id))
                if channel:
                    channels.append(channel)
                else:
                    to_remove.append(channel_id)
                    await utils.safe_send(ctx, f"Removed {channel_id} from list of excepted channels (couldn't find it).")
            for channel_id in to_remove:
                ignore_list.remove(channel_id)
        except KeyError:
            return

        # sort list alphabetically
        # channels = sorted(channels, key=lambda c: utils.rem_emoji_url(c.name.casefold()))

        # sort list by channel position
        def sort_fun(c):
            if isinstance(c, discord.CategoryChannel):
                return float(f"{c.position + 1}.0")
            category = c.category.position or 0
            position = c.position if hasattr(c, "position") else getattr(c.parent, "position", 999)
            return float(f"{category + 1}.{position + 1}")

        channels = sorted(channels, key=sort_fun)

        if channels:
            string = "__List of channels excepted from hardcore__:\n" + \
                '\n'.join([c.mention for c in channels])
            await utils.safe_send(ctx, string)

    @commands.command(aliases=['git'])
    @commands.bot_has_permissions(send_messages=True)
    async def github(self, ctx):
        """Gives my github page"""
        await utils.safe_send(ctx, 'https://github.com/ryry013/Rai')

    @commands.command()
    @commands.bot_has_permissions(send_messages=True)
    async def ping(self, ctx, x=1):
        """sends back 'hello'"""
        latency = str(round(self.bot.latency * 1000, x))
        fortnights = 0.00000082672 * self.bot.latency
        fortnights = f"{round(fortnights, 11):.11f} fortnights"
        if ctx.author.id == 233487484791685120:
            await utils.safe_send(ctx, fortnights)
        else:
            await utils.safe_send(ctx, latency + 'ms')

    @commands.command()
    @commands.bot_has_permissions(send_messages=True)
    async def invite(self, ctx):
        """Gives an invite to bring this bot to your server"""
        modchat = self.bot.get_guild(MODCHAT_SERVER_ID)
        if modchat:
            members = modchat.members
        else:
            members = []
        if ctx.author in members or ctx.author.id == self.bot.owner_id:
            await utils.safe_send(ctx, discord.utils.oauth_url(self.bot.user.id,
                                                               permissions=discord.Permissions(permissions=27776)))
        else:
            await utils.safe_send(ctx, "Sorry, the bot is currently not public. "
                                  "The bot owner can send you an invite link.")

    @commands.command()
    @commands.guild_only()
    @commands.bot_has_permissions(send_messages=True)
    async def pencil(self, ctx):
        """Adds a pencil to your name. Rai cannot edit the nickname of someone above it on the role list"""
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.NotFound):
            pass
        try:
            await ctx.author.edit(nick=ctx.author.display_name + '📝')
            msg_text = "I've added 📝 to your name.  This means you wish to be corrected in your sentences"
            await utils.safe_send(ctx, msg_text, delete_after=7.0)
        except discord.Forbidden:
            await utils.safe_send(ctx, "I lack the permissions to change your nickname", delete_after=7.0)
        except discord.HTTPException:
            try:
                await ctx.message.add_reaction('💢')
            except discord.NotFound:
                pass

    @commands.command()
    @commands.guild_only()
    @commands.bot_has_permissions(send_messages=True)
    async def eraser(self, ctx):
        """Erases the pencil from `;pencil`. Rai cannot edit the nicknames of users above it on the role list."""
        try:
            await ctx.author.edit(nick=ctx.author.display_name[:-1])
            await ctx.message.add_reaction('◀')
        except discord.Forbidden:
            await utils.safe_send(ctx, "I lack the permissions to change your nickname")

    @commands.command(aliases=['ryry'])
    @commands.bot_has_permissions(send_messages=True)
    async def ryan(self, ctx):
        """Posts a link to the help docs server for my bot"""
        await utils.safe_send(ctx, "You can find some shitty docs for how to use my bot here: "
                              "https://github.com/ryry013/Rai/blob/master/README.md \n"
                              "You can ask questions and find some further details here: https://discord.gg/7k5MMpr")

    @commands.command(aliases=[';p', ';s', ';play', ';skip', '_;', '-;', ')', '__;', '___;', ';leave', ';join',
                               ';l', ';q', ';queue', ';pause', ';volume', ';1', ';vol', ';np', ';list'], hidden=True)
    async def ignore_commands_list(self, ctx):
        pass

    @commands.command(aliases=['cl', 'checklanguage'])
    @commands.bot_has_permissions(send_messages=True)
    @commands.cooldown(1, 15, type=commands.BucketType.user)
    @commands.check(lambda x: getattr(x.guild, "id", None) in [SP_SERVER_ID, 759132637414817822])
    async def check_language(self, ctx, *, msg: str):
        """Shows what's happening behind the scenes for hardcore mode.  Will try to detect the language that your\
        message was typed in, and display the results.  Note that this is non-deterministic code, which means\
        repeated results of the same exact message might give different results every time.

        Usage: `;cl <text you wish to check>`"""
        if not ctx.guild:
            return
        stripped_msg = utils.rem_emoji_url(msg)
        if len(msg) > 900:
            await utils.safe_send(ctx, "Please pick a shorter test  message")
            return
        if not stripped_msg:
            stripped_msg = ' '
        if ctx.guild.id in [SP_SERVER_ID, 759132637414817822]:
            probs = self.bot.langdetect.predict_proba([stripped_msg])[0]
            lang_result = f"English: {round(probs[0], 3)}\nSpanish: {round(probs[1], 3)}"
            ctx.command.reset_cooldown(ctx)
        else:
            await utils.safe_send(ctx, "The language module being used by Rai no longer works. A new one will be found.")
            return
        strng = f"Your message:```{msg}```" \
            f"The message I see (no emojis or urls): ```{stripped_msg}```" \
            f"The language I detect: ```{lang_result}```"
        await utils.safe_send(ctx, strng)

    @commands.command(aliases=['server', 'info', 'sinfo'])
    @commands.cooldown(1, 30, type=commands.BucketType.channel)
    @commands.bot_has_permissions(send_messages=True, embed_links=True)
    async def serverinfo(self, ctx):
        """Shows info about this server"""
        guild = ctx.guild
        if not guild:
            await utils.safe_send(ctx,
                                  f"{ctx.channel}.  Is that what you were looking for?  (Why are you trying to call info "
                                  f"on 'this server' in a DM?)")
            return
        em = discord.Embed(title=f"**{guild.name}**",
                           description=f"**ID:** {guild.id}",
                           timestamp=guild.created_at,
                           colour=discord.Colour(0x877AD6))
        em.set_thumbnail(url=guild.icon.replace(static_format='png').url)
        if hasattr(guild, "region"):
            em.add_field(name="Region", value=guild.region)
        em.add_field(
            name="Channels", value=f"{len(guild.text_channels)} text / {len(guild.voice_channels)} voice")
        em.add_field(name="Verification Level", value=guild.verification_level)
        em.add_field(name="Guild created on (UTC)",
                     value=guild.created_at.strftime("%Y/%m/%d %H:%M:%S"))
        em.add_field(name="Number of members", value=ctx.guild.member_count)

        if guild.afk_channel:
            em.add_field(name="Voice AFK Timeout",
                         value=f"{guild.afk_timeout // 60} mins → {guild.afk_channel.mention}")

        if guild.explicit_content_filter != "disabled":
            em.add_field(name="Explicit Content Filter",
                         value=guild.explicit_content_filter)

        if guild.id not in [JP_SERVER_ID, SP_SERVER_ID]:
            em.add_field(name="Server owner", value=f"{str(guild.owner)}")

        # count top 6 member roles
        if len(guild.members) < 60000:
            role_count = Counter(role.name for member in guild.members
                                 for role in member.roles if not role.is_default())

            top_six_roles = '\n'.join(
                f"{role}: {count}" for role, count in role_count.most_common(6))
            em.add_field(
                name=f"Top 6 roles (out of {len(guild.roles)})", value=top_six_roles)
        else:
            em.add_field(name="Roles", value=str(len(guild.roles)))

        how_long_ago = discord.utils.utcnow() - guild.created_at
        days = how_long_ago.days
        years = days // 365
        bef_str = ''
        if years:
            bef_str = f"{years} years, "
        months = (days - 365 * years) // 30.416666666666668
        if months:
            bef_str += f"{int(months)} months, "
        days = days - 365 * years - round(30.416666666666668 * months)
        bef_str += f"{days} days"
        em.set_footer(text=f"Guild created {bef_str} ago on:")
        if len(em.fields) % 2 == 0:
            two = em.fields[-2]
            em.add_field(name=two.name, value=two.value)
            em.remove_field(-3)
        try:
            await utils.safe_send(ctx, embed=em)
        except discord.Forbidden:
            pass

    @commands.group(invoke_without_command=True, aliases=['gb', 'gbl', 'blacklist'], hidden=True)
    @blacklist_check()
    async def global_blacklist(self, ctx):
        """A global blacklist for banning spammers, requires three votes from mods from three different servers"""
        config = hf.database_toggle(ctx.guild, self.bot.db['global_blacklist'])
        if config['enable']:
            if not ctx.me.guild_permissions.ban_members:
                await utils.safe_send(ctx,
                                      'I lack the permission to ban members.  Please fix that before enabling this module')
                hf.database_toggle(ctx.guild, self.bot.db['global_blacklist'])
                return
            await utils.safe_send(ctx,
                                  "Enabled the global blacklist on this server.  Anyone voted into the blacklist by three "
                                  "mods and joining your server will be automatically banned.  "
                                  "Type `;global_blacklist residency` to claim your residency on a server.")
        else:
            await utils.safe_send(ctx, "Disabled the global blacklist.  "
                                  "Anyone on the blacklist will be able to join  your server.")

    @global_blacklist.command(name='reason', aliases=['edit'])
    @blacklist_check()
    async def blacklist_reason(self, ctx, entry_message_id, *, reason):
        """Add a reason to a blacklist entry: `;gbl reason <message_id> <reason>`"""
        blacklist_channel = self.bot.get_channel(BLACKLIST_CHANNEL_ID)

        # convert entry_message_id to int, including case if it's a message link
        entry_message_id_match = re.search(r'\d{17,22}$', entry_message_id)
        if not entry_message_id_match:
            await utils.safe_send(ctx, "Please input a valid message ID or link to the message you want to edit.")
            return
        if len(reason) > 1024:
            await utils.safe_send(ctx, "The reason must be 1,024 characters or fewer.")
            return

        async with self.blacklist_lock:
            try:
                entry_message = await blacklist_channel.fetch_message(int(entry_message_id_match.group()))
            except discord.NotFound:
                await utils.safe_send(ctx, f"I couldn't find that message in {blacklist_channel.mention}.")
                return
            if entry_message.embeds:
                embed = entry_message.embeds[0]
                for index, field in enumerate(embed.fields):
                    if field.name == 'Reason':
                        embed.set_field_at(index, name=field.name, value=reason, inline=field.inline)
                        await entry_message.edit(embed=embed)
                        await utils.safe_send(ctx, f"Changed reason of {entry_message.jump_url}\n"
                                              f"Old reason: ```{field.value}```")
                        return
            await utils.safe_send(ctx, "I couldn't find a reason on that blacklist entry.")

    @global_blacklist.command(name='remove', alias=['delete'])
    @blacklist_check()
    async def blacklist_remove(self, ctx, entry_message_id):
        """Removes a voting entry from the blacklist channel."""
        blacklist_channel = self.bot.get_channel(BLACKLIST_CHANNEL_ID)
        
        # convert entry_message_id to int, including case if it's a message link
        entry_message_id_match = re.search(r'\d{17,22}$', entry_message_id)
        if not entry_message_id_match:
            await utils.safe_send(ctx, "Please input a valid message ID or link to the message you want to edit.")
            return

        async with self.blacklist_lock:
            try:
                entry_message = await blacklist_channel.fetch_message(int(entry_message_id_match.group()))
            except discord.NotFound:
                await utils.safe_send(ctx, f"I couldn't find that message in {blacklist_channel.mention}.")
                return
            embed = entry_message.embeds[0] if entry_message.embeds else None
            target_id = entry_user_id(embed) if embed else None
            if not target_id or entry_message.author.id != self.bot.user.id:
                await utils.safe_send(ctx, "That message is not a blacklist entry.")
                return

            config = self.bot.db['global_blacklist']
            pending = config['votes'].get(target_id)
            if pending and pending['message'] != entry_message.id:
                await utils.safe_send(ctx, "Please use the message ID for the active blacklist entry.")
                return
            await entry_message.delete()
            config['blacklist'][:] = [user_id for user_id in config['blacklist'] if str(user_id) != target_id]
            config['votes'].pop(target_id, None)

        embed.colour = 0x00FF00
        embed.description = f'**Entry removed by {discord.utils.escape_markdown(str(ctx.author))}**'
        await blacklist_channel.send(embed=embed)

        await ctx.message.add_reaction('✅')

    @global_blacklist.command()
    @blacklist_check()
    async def residency(self, ctx):
        """Claims your residency on a server"""
        config = self.bot.db['global_blacklist']['residency']
        if ctx.guild.id == MODCHAT_SERVER_ID:
            await utils.safe_send(ctx, "You can't claim residency here. Please do this command on the server you mod.")
            return

        if str(ctx.author.id) in config:
            server = self.bot.get_guild(config[str(ctx.author.id)])
            await utils.safe_send(ctx,
                                  f"You've already claimed residency on {server.name}.  You can not change this without "
                                  f"talking to Ryan.")
            return

        await utils.safe_send(ctx,
                              f"For the purpose of maintaining fairness in a ban, you're about to claim your mod residency"
                              f" to `{ctx.guild.name}`.  This can not be changed without talking to Ryan.  "
                              f"Do you wish to continue?\n\nType `yes` or `no` (case insensitive).")
        msg = await self.bot.wait_for('message',
                                      timeout=25.0,
                                      check=lambda m: m.author == ctx.author and m.channel == ctx.channel)

        if msg.content.casefold() == 'yes':  # register
            config[str(ctx.author.id)] = ctx.guild.id
            await utils.safe_send(ctx,
                                  f"Registered your residency to `{ctx.guild.name}`.  Type `;global_blacklist add <ID>`"
                                  f" to vote on a user for the blacklist")

        elif msg.content.casefold() == 'no':  # cancel
            await utils.safe_send(ctx, "Understood.  Exiting module.")

        else:  # invalid response
            await utils.safe_send(ctx, "Invalid response")

    @blacklist_check()
    @global_blacklist.command(aliases=['vote'], name="add")
    async def blacklist_add(self, ctx, *, args):
        """Add people to the blacklist"""
        targets = []
        reason = "None given"
        args = args.split()
        for index, arg in enumerate(args):
            match = re.fullmatch(r'(?:<@!?([0-9]{17,22})>|([0-9]{17,22}))', arg)
            if not match:
                reason = ' '.join(args[index:])
                break
            targets.append(match[1] or match[2])
        if not targets:
            await utils.safe_send(ctx, "Provide a Discord user ID or mention to vote.")
            return
        if len(reason) > 1024:
            await utils.safe_send(ctx, "The reason must be 1,024 characters or fewer.")
            return
        for target_id in targets:
            result = await self.cast_blacklist_vote(ctx.author, target_id, reason)
            await utils.safe_send(ctx, result, allowed_mentions=discord.AllowedMentions.none())

    async def cast_blacklist_vote(self, voter, target_id, reason=None, *, entry_id=None, source_url=None):
        config = self.bot.db['global_blacklist']
        voter_guild = config['residency'].get(str(voter.id))
        if voter.bot or not voter_guild:
            return BLACKLIST_RESIDENCY_REQUIRED

        channel = self.bot.get_channel(BLACKLIST_CHANNEL_ID)
        async with self.blacklist_lock:
            if any(str(user_id) == target_id for user_id in config['blacklist']):
                return f"Account {target_id} is already blacklisted."

            pending = config['votes'].get(target_id)
            if entry_id is not None and (not pending or pending['message'] != entry_id):
                return "Voting has closed on this blacklist entry."

            voter_name = discord.utils.escape_markdown(voter.name)
            if not pending:
                target = self.bot.get_user(int(target_id))
                if not target:
                    try:
                        target = await self.bot.fetch_user(int(target_id))
                    except discord.HTTPException:
                        pass
                embed = discord.Embed(title=str(target) if target else 'Unknown account')
                set_vote_status(embed, 1)
                embed.add_field(name='Account ID', value=f'`{target_id}`', inline=False)
                embed.add_field(name='Reason', value=reason or 'None given', inline=False)
                if source_url:
                    embed.add_field(name='Source', value=f'[Ban crosspost]({source_url})', inline=False)
                embed.add_field(name='Voters', value=voter_name, inline=False)
                message = await channel.send(embed=embed, view=vote_view())
                config['votes'][target_id] = {'votes': [voter_guild], 'message': message.id}
                return f"Vote recorded. [Open the blacklist entry]({message.jump_url})."

            servers = pending['votes']
            recorded_servers = {str(server_id) for server_id in servers}
            if str(voter_guild) in recorded_servers:
                return f"Someone from your server already voted on account {target_id}."

            message = await channel.fetch_message(pending['message'])
            embed = message.embeds[0].copy() if message.embeds else None
            if not embed or message.author.id != self.bot.user.id or entry_user_id(embed) != target_id:
                return "Rai couldn't read the active blacklist entry."

            count = len(recorded_servers) + 1
            complete = count >= VOTES_REQUIRED
            for index, field in enumerate(embed.fields):
                if field.name == 'Voters':
                    embed.set_field_at(index, name=field.name, value=f'{field.value}, {voter_name}', inline=field.inline)
                    break
            if any(field.name == 'Account ID' for field in embed.fields):
                set_vote_status(embed, count)
            else:
                # Older cards could display a third vote without recording its server.
                tally = re.search(r'\((\d+) votes?\)$', embed.title)
                displayed_count = int(tally[1]) + 1
                embed.title = f'{embed.title[:tally.start()]}({displayed_count} votes)'
                if complete:
                    embed.colour = 0xFF0000

            if complete:
                await message.edit(embed=embed, view=None)
                del config['votes'][target_id]
                config['blacklist'].append(int(target_id))
                return f"Vote recorded. Account {target_id} is now blacklisted."

            await message.edit(embed=embed)
            servers.append(voter_guild)
            return f"Vote recorded for account {target_id} ({count}/{VOTES_REQUIRED} servers)."

    async def vote_from_message(self, message, voter):
        if not message or message.author.id != self.bot.user.id or not message.embeds:
            return "This message is not a Rai blacklist entry or ban crosspost."

        embed = message.embeds[0]
        if message.channel.id == BLACKLIST_CHANNEL_ID:
            target_id = entry_user_id(embed)
            if target_id:
                return await self.cast_blacklist_vote(voter, target_id, entry_id=message.id)
        elif message.channel.id == BANS_CHANNEL_ID:
            description = embed.description or ''
            target = re.match(r'[^\n]+\n\(([0-9]{17,22})\)\n', description)
            reason = re.search(r'^__Reason__: (.+)\Z', description, flags=re.MULTILINE | re.DOTALL)
            if target and reason:
                return await self.cast_blacklist_vote(voter, target[1], reason[1][:1024], source_url=message.jump_url)

        return "Voting is unavailable on this message."

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if (interaction.type == discord.InteractionType.component
                and (interaction.data or {}).get('custom_id') == HARDCORE_AGREE_CUSTOM_ID):
            await self.hardcore_agree(interaction)
            return
        if (interaction.type != discord.InteractionType.component
                or interaction.channel_id not in (BLACKLIST_CHANNEL_ID, BANS_CHANNEL_ID)
                or (interaction.data or {}).get('custom_id') != VOTE_CUSTOM_ID):
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.vote_from_message(interaction.message, interaction.user)
        except discord.NotFound:
            result = "Rai couldn't find the active blacklist entry."
        except discord.HTTPException:
            await interaction.followup.send("Discord couldn't update the blacklist vote. Try again in a moment.",
                                            ephemeral=True)
            raise
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if (payload.channel_id not in (BLACKLIST_CHANNEL_ID, BANS_CHANNEL_ID) or payload.emoji.name != '⬆'
                or not payload.member or payload.member.bot):
            return

        channel = self.bot.get_channel(payload.channel_id)
        if not channel:
            return
        try:
            message = await channel.fetch_message(payload.message_id)
            await self.vote_from_message(message, payload.member)
        except discord.NotFound:
            return
        if (message.author.id == self.bot.user.id
                and str(payload.user_id) not in self.bot.db['global_blacklist']['residency']):
            try:
                await payload.member.send(BLACKLIST_RESIDENCY_REQUIRED)
            except discord.Forbidden:
                pass

    @global_blacklist.command(name='list')
    @blacklist_check()
    async def blacklist_list(self, ctx):
        """Lists the users with residencies on each server"""
        users_str = ''
        users_dict = {}
        config = self.bot.db['global_blacklist']['residency']
        for user_id in config:
            user = self.bot.get_user(int(user_id))
            guild = self.bot.get_guild(config[user_id])
            if guild in users_dict:
                users_dict[guild].append(user)
            else:
                users_dict[guild] = [user]
        for guild in users_dict:
            try:
                users_str += f"**{guild.name}:** {', '.join([user.name for user in users_dict[guild]])}\n"
            except AttributeError:
                pass
        emb = discord.Embed(title="Global blacklist residencies", description="Listed below is a breakdown of who "
                                                                              "holds residencies in which servers.\n\n")
        emb.description += users_str
        await utils.safe_send(ctx, embed=emb)

    @global_blacklist.command(name="sub")
    @blacklist_check()
    async def blacklist_bansub(self, ctx):
        """Subscribes yourself to pings for your server"""
        # a list of which server IDs a user is subscribed to
        guild = self.bot.get_guild(MODCHAT_SERVER_ID)
        subbed_roles: list = self.bot.db['bansub']['user_to_role'].setdefault(
            str(ctx.author.id), [])
        user_role_ids = [role.id for role in ctx.author.roles if str(
            role.color) == "#3498db"]  # only want blue roles
        selection_dictionary = {}  # for later when the user selects a role to toggle
        # links a guild ID to the corresponding role
        guild_id_to_role: dict = self.bot.db['bansub']['guild_to_role']
        # reverses the dictionary
        role_to_guild_id = {guild_id_to_role[a]: a for a in guild_id_to_role}

        # ########################## DISPLAYING CURRENT SUBSCRIPTIONS ###########################

        counter = 1
        if not subbed_roles:
            msg = "You are currently not subscribed to pings for any servers.\n"
        else:
            msg = "You are currently subscribed to pings for the following servers: \n"
            for role_id in subbed_roles:  # a list of role IDs corresponding to server roles
                if role_id in user_role_ids:
                    user_role_ids.remove(role_id)
                role: discord.Role = guild.get_role(role_id)
                msg += f"    {counter}) {role.name}\n"
                selection_dictionary[counter] = role.id
                counter += 1

        msg += "\nHere are the roles to which you're not subscribed:\n"
        for role_id in user_role_ids:  # remaining here should only be the unsubscribed roles on the user's profile
            role: discord.Role = guild.get_role(role_id)
            msg += f"    {counter}) {role.name}\n"
            selection_dictionary[counter] = role.id
            counter += 1

        # ########################## ASK FOR WHICH ROLE TO TOGGLE ########################

        msg += "\nTo toggle the subscription for a role, please input now the number for that role."
        await utils.safe_send(ctx, msg)
        try:
            resp = await self.bot.wait_for("message", timeout=20.0,
                                           check=lambda m: m.author == ctx.author and m.channel == ctx.channel)
        except asyncio.TimeoutError:
            await utils.safe_send(ctx, "Module timed out.")
            return
        try:
            resp = int(resp.content)
        except ValueError:
            await utils.safe_send(ctx, "Sorry, I didn't understand your response. Please input only a single number.")
            return
        if resp not in selection_dictionary:
            await utils.safe_send(ctx, "Sorry, I didn't understand your response. Please input only a single number.")
            return

        # ################################ TOGGLE THE ROLE #################################

        role_selection: int = selection_dictionary[resp]
        if role_selection in subbed_roles:
            subbed_roles.remove(role_selection)
            await utils.safe_send(ctx, "I've unsubcribed you from that role.")
        else:
            #      ####### Possibly match a role to a guild ########
            if role_selection not in role_to_guild_id:
                await utils.safe_send(ctx, "Before we continue, you need to tell me which server corresponds to that role."
                                      " We'll only need to do this once for your server. Please tell me either the "
                                      "server ID of that server, or the exact name of it.")
                try:
                    resp = await self.bot.wait_for("message", timeout=20.0,
                                                   check=lambda m: m.author == ctx.author and m.channel == ctx.channel)
                    resp = resp.content
                except asyncio.TimeoutError:
                    await utils.safe_send(ctx, "Module timed out.")
                    return

                if re.search(r'^\d{17,22}$', resp):  # user specifies a guild ID
                    guild = self.bot.get_guild(int(resp))
                    if not guild:
                        await utils.safe_send(ctx, "I couldn't find the guild corresponding to that ID. "
                                              "Please start over.")
                        return
                else:  # user probably specified a guild name
                    guild = discord.utils.find(
                        lambda g: g.name == resp, self.bot.guilds)
                    if not guild:
                        await utils.safe_send(ctx, "I couldn't find the guild corresponding to that guild name. "
                                              "Please start over.")
                        return
                guild_id_to_role[str(guild.id)] = role_selection

            #     ####### Add the role #######
            subbed_roles.append(role_selection)
            await utils.safe_send(ctx, "I've added you to the subscriptions for that role. I'll ping you for that server.")

    @global_blacklist.command(name="ignore")
    @blacklist_check()
    async def blacklist_ignore(self, ctx, user_id):
        """Types ;gbl ignore <id> to remove a user from (or add back to) all future logging in the bans channel.
        Use this for test accounts, alt accounts, etc."""
        try:
            user_id = int(user_id)
            if not (17 < len(str(user_id)) < 22):
                raise ValueError
        except ValueError:
            await utils.safe_send(ctx, "Please input a valid ID.")
            return
        if user_id in self.bot.db['bansub']['ignore']:
            self.bot.db['bansub']['ignore'].remove(user_id)
            await utils.safe_send(ctx, embed=utils.red_embed("I've removed that user from the ignore list."))
        else:
            self.bot.db['bansub']['ignore'].append(user_id)
            await utils.safe_send(ctx, embed=utils.green_embed("I've added that user to the ignore list for ban logging."))

    @commands.command()
    @commands.guild_only()
    async def lsar(self, ctx, page_num=1):
        """Lists self-assignable roles (type `;lsar <page number>` to view other pages, example: `;lsar 2`)."""
        if not ctx.guild:
            return
        roles_list = []
        config = self.bot.db['SAR'].setdefault(str(ctx.guild.id), {'0': []})
        for group in config.copy():
            if len(config[group]) == 0:
                del config[group]
        groups = sorted([int(key) for key in config])
        groups = [str(i) for i in groups]
        for group in groups:
            for role in config[group]:
                roles_list.append((group, role))
        role_list_str = f"**There are {len(roles_list)} self-assignable roles**\n"
        if len(roles_list) == 1:
            role_list_str = role_list_str.replace(
                'roles', 'role').replace('are', 'is')
        current_group = ''
        try:
            current_group = roles_list[20 * (page_num - 1)][0]
            role_list_str += f"⟪Group {current_group}⟫\n"
        except IndexError:
            pass

        for role_tuple in roles_list[20 * (page_num - 1):20 * page_num]:
            if current_group != role_tuple[0]:
                current_group = groups[groups.index(current_group) + 1]
                role_list_str += f"\n⟪Group {current_group}⟫\n"

            role = ctx.guild.get_role(role_tuple[1])
            if not role:
                await ctx.send(f"Couldn't find role with ID {role_tuple[1]}. Removing from self-assignable roles.")
                config[current_group].remove(role_tuple[1])
                continue
            role_list_str += f"⠀{role.name}\n"

        emb = discord.Embed(description=role_list_str,
                            color=discord.Color(int('00ff00', 16)))
        num_of_pages = (len(roles_list) // 20) + 1
        footer_text = f"{page_num} / {num_of_pages}"
        if page_num <= num_of_pages:
            footer_text += f" ・ (view the next page: ;lsar {page_num + 1})"
        emb.set_footer(text=footer_text)
        await utils.safe_send(ctx, embed=emb)

    @commands.command(hidden=True)
    @commands.bot_has_permissions(send_messages=True, embed_links=True, manage_roles=True)
    async def i(self, ctx, *, role_name):
        if role_name[:2] == 'am':
            await ctx.invoke(self.iam, role_name=role_name[3:])

    @staticmethod
    def iam_find_role(ctx, r_name):
        r_name = r_name.casefold()
        found_role: Optional[discord.Role] = discord.utils.find(
            lambda r: r.name.casefold() == r_name, ctx.guild.roles)
        if not found_role:
            if 3 <= len(r_name):
                found_role = discord.utils.find(
                    lambda r: r.name.casefold().startswith(r_name), ctx.guild.roles)
                if not found_role:
                    if 3 <= len(r_name) <= 6:
                        found_role = discord.utils.find(lambda r: l_dist(r.name.casefold()[:len(r_name)], r_name) <= 1,
                                                        ctx.guild.roles)
                    elif 6 < len(r_name):
                        found_role = discord.utils.find(lambda r: l_dist(r.name.casefold()[:len(r_name)], r_name) <= 3,
                                                        ctx.guild.roles)
        return found_role

    @commands.command(aliases=['im'])
    @commands.bot_has_permissions(send_messages=True, embed_links=True, manage_roles=True)
    @commands.guild_only()
    async def iam(self, ctx, *, role_name):
        """Command used to self-assign a role. Type `;iam <role name>`. Type `;lsar` to see the list of roles.

        You can also just type the beginning of a role name and it will find it. You can also slightly misspel it.

        Example: `;iam English`"""
        if not ctx.guild:
            return
        if str(ctx.guild.id) not in self.bot.db['SAR']:
            return
        config = self.bot.db['SAR'][str(ctx.guild.id)]
        role_name = role_name.casefold()
        found_role = self.iam_find_role(ctx, role_name)
        if not found_role:
            await utils.safe_send(ctx,
                                  embed=utils.red_embed(f"**{str(ctx.author)}** No role found"))
            return

        if found_role in ctx.author.roles:
            await utils.safe_send(ctx, embed=utils.red_embed(f"**{str(ctx.author)}** "
                                                             f"You already have that role"))
            return

        for group in config:
            for role_id in config[group]:
                if found_role.id == role_id:
                    try:
                        await ctx.author.add_roles(found_role)
                    except discord.Forbidden:
                        await utils.safe_send(ctx, "Sorry, I could not add roles to that user!")
                        return
                    await utils.safe_send(ctx, embed=utils.green_embed(
                        f"**{str(ctx.author)}** You now have"
                        f" the **{found_role.name}** role."))
                    return

    @commands.command(aliases=['iamn', '!iam'])
    @commands.guild_only()
    @commands.bot_has_permissions(send_messages=True, embed_links=True, manage_roles=True)
    async def iamnot(self, ctx, *, role_name):
        """Command used to remove a self-assigned role"""
        if str(ctx.guild.id) not in self.bot.db['SAR']:
            return
        config = self.bot.db['SAR'][str(ctx.guild.id)]

        found_role = self.iam_find_role(ctx, role_name)
        if not found_role:
            await utils.safe_send(ctx,
                                  embed=utils.red_embed(f"**{str(ctx.author)}** No role found"))
            return

        if found_role not in ctx.author.roles:
            await utils.safe_send(ctx, embed=utils.red_embed(f"**{str(ctx.author)}** "
                                                             f"You don't have that role"))
            return

        for group in config:
            for role_id in config[group]:
                if found_role.id == role_id:
                    await ctx.author.remove_roles(found_role)
                    await utils.safe_send(ctx,
                                          embed=utils.green_embed(
                                              f"**{str(ctx.author)}** You no longer have "
                                              f"the **{found_role.name}** role."))
                    return

        await utils.safe_send(ctx, embed=utils.red_embed(f"**{str(ctx.author)}** That role is not "
                                                         f"self-assignable."))

    @commands.command(aliases=['vmute', 'vm'])
    @hf.is_voicemod()
    @commands.bot_has_permissions(manage_roles=True, embed_links=True)
    async def voicemute(self, ctx, *, args):
        """Mutes a user.  Syntax: `;voicemute [time] <member> [reason]`.
        Example: `;voicemute 1d2h 12345678901234567`"""
        if await ciri.redirect(ctx, "vm", args):
            return
        # This tag will signify to Rai that it should treat the command as a voice mute
        invisible_character = "⠀"
        args = f"{invisible_character}voice_mute_tag{invisible_character}" + args
        print('args in voice mute: ', args)
        await ctx.invoke(self.bot.get_command('mute'), args=args)

        return

    @commands.command(aliases=['vum', 'vunmute'])
    @hf.is_voicemod()
    @commands.bot_has_permissions(manage_roles=True, embed_links=True)
    async def voiceunmute(self, ctx, target_in, guild=None):
        """Unmutes a user"""
        if not guild:
            guild = ctx.guild
            target: discord.Member = await utils.member_converter(ctx, target_in)
        else:
            guild = self.bot.get_guild(int(guild))
            target: discord.Member = guild.get_member(int(target_in))
        try:
            config = self.bot.db['voice_mutes'][str(guild.id)]
        except IndexError:
            return
        role = guild.get_role(config['role'])

        failed = False
        if target:
            target_id = target.id
            try:
                await target.remove_roles(role)
                failed = False
            except discord.HTTPException:
                pass

        else:
            if ctx.author == ctx.bot.user:
                target_id = target_in
            else:
                return

        if str(target_id) in config['timed_mutes']:
            del config['timed_mutes'][str(target_id)]

        if ctx.author != ctx.bot.user:
            emb = discord.Embed(description=f"**{str(target)}** has been unmuted.",
                                color=discord.Color(int('00ffaa', 16)))
            await utils.safe_send(ctx, embed=emb)

        if not failed:
            return True

    @commands.command(aliases=['sm'])
    @commands.bot_has_permissions(send_messages=True)
    @commands.guild_only()
    async def selfmute(self, ctx: commands.Context, time: Optional[str] = None):
        """Irreversible mutes yourself for a certain amount of time. Use like `;selfmute <amount of time>`.

        Examples:
        - `;selfmute 3h`   Mute yourself for three hours
        - `;selfmute 5d12h`    Mute yourself for 5d12h"""
        # redirect owner usage to owner.self_mute_owner()
        if ctx.author.id == self.bot.owner_id:
            owner_cog = self.bot.get_cog('Owner')
            if owner_cog:
                await owner_cog.self_mute_owner(ctx, time)
                return
        if not ctx.channel.permissions_for(ctx.guild.me).manage_messages:
            await utils.safe_send(ctx, "This command works by manually deleting all the messages of the self-muted user, "
                                  "but Rai currently lacks the `Manage Messages` permission, so you can't use this "
                                  "command.")
            return

        if ctx.guild.id == JP_SERVER_ID:
            # check if ctx.author's highest role is higher than Rai's, and only if then, allow the command
            if ctx.author.top_role < ctx.guild.me.top_role:
                await utils.safe_send(ctx, "Please use Ciri's version of that command in this server: "
                                      "`,selfmute` or `,sm`.")
                return

        if ctx.channel.id != 247135634265735168 and ctx.guild.id == SP_SERVER_ID:
            await utils.safe_reply(ctx, "Please use the selfmute command in the bot channel: "
                                   "<#247135634265735168>")
            return

        if ctx.channel.id != 415356500676968448 and ctx.guild.id == CL_SERVER_ID:
            await utils.safe_reply(ctx, "Please use the selfmute command in the bot spam channel: "
                                   "<#415356500676968448>")
            return

        if time:
            try:
                if self.bot.db['selfmute'][str(ctx.guild.id)][str(ctx.author.id)]['enable']:
                    await utils.safe_send(ctx, "You're already muted. No saving you now.")
                    return
            except KeyError:
                pass
        else:
            await utils.safe_send(ctx, "You need to put something! Please give a length of time like 3d, 2h, 5d2h, 5m.")
            return

        if neg := time.startswith("-"):  # negative time
            time = time[1:]  # remove negative sign
        try:
            # length = [days, hours, minutes, seconds]
            time_string, length = hf.parse_time(f"{time}")
        except OverflowError:
            await utils.safe_reply(ctx, "You chose way too big of a number! Please choose a smaller one.")
            return
        if not time_string:
            await ctx.message.reply("Please give a length of time like 3d, 2h, 5d2h, 5m.")
            return
        delta_obj = timedelta(
            days=length[0], hours=length[1], minutes=length[2], seconds=length[3])
        if not neg and delta_obj.total_seconds() > 28 * 24 * 60 * 60:  # if length is longer than 28d
            await utils.safe_send(ctx, "Please choose a time less than 28d")
            return

        delta_str = format_interval(delta_obj)  # remove last space

        if not neg:
            conf_msg = (f"You are about to irreversibly mute yourself for {delta_str}. "
                        f"Is this really what you want to do? The mods of this server CANNOT undo "
                        f"this.\nType 'Yes' to confirm.")
        else:
            delta_str = "-" + delta_str
            conf_msg = (f"You are about to irreversibly mute yourself for... {delta_str}? You want to mute yourself "
                        f"for negative time? Well, the mods of the server cannot undo this. Type 'yes' to confirm.")
        conf = await utils.safe_reply(ctx.message, conf_msg)

        msg = ctx.message
        try:
            msg = await self.bot.wait_for('message',
                                          timeout=45,
                                          check=lambda m: m.author == ctx.author and m.channel == ctx.channel)

            if msg.content.casefold() == 'yes':  # confirm
                config = self.bot.db['selfmute'].setdefault(
                    str(ctx.guild.id), {})
                if neg:
                    # unmute after half a second
                    delta_obj = timedelta(seconds=0.5)

                timeout_started_at = discord.utils.utcnow()
                manual_fallback = False
                try:
                    await ctx.author.timeout(delta_obj, reason="RAI_SELFMUTE")
                except (discord.Forbidden, discord.HTTPException):
                    manual_fallback = True

                if manual_fallback:
                    # The fallback begins only after Discord rejects the native timeout.
                    unmute_time = discord.utils.utcnow() + delta_obj
                else:
                    unmute_time = timeout_started_at + delta_obj
                timestamp = int(unmute_time.timestamp())

                selfmute_entry = {'enable': manual_fallback, 'time': timestamp}
                config[str(ctx.author.id)] = selfmute_entry

                await conf.reply(f"Muted {ctx.author.display_name} for {delta_str}. This is irreversible.\n"
                                 f"Unmute time: <t:{timestamp}> (<t:{timestamp}:R>)")

                if manual_fallback and delta_obj < timedelta(minutes=5):
                    # Awaiting here keeps only this command task alive; it does not
                    # block Rai's event loop. The background sweep remains a fallback
                    # if this task is cancelled by a restart or reload.
                    remaining_seconds = max(
                        0.0,
                        (unmute_time - discord.utils.utcnow()).total_seconds(),
                    )
                    await asyncio.sleep(remaining_seconds)

                    user_id = str(ctx.author.id)
                    if config.get(user_id) is selfmute_entry:
                        del config[user_id]
                        try:
                            await utils.safe_send(ctx.author, "Your selfmute has expired.")
                        except discord.Forbidden:
                            pass

            elif msg.content.casefold() in ['no', 'cancel']:
                raise asyncio.TimeoutError

        except asyncio.TimeoutError:
            await utils.safe_reply(msg, "Canceling.")
            return

    @commands.command(hidden=True, aliases=['pingmods'])
    @commands.check(lambda ctx: ctx.guild.id in [SP_SERVER_ID, RY_SERVER_ID] if ctx.guild else False)
    async def pingstaff(self, ctx):
        """Puts a `@here` ping into the staff channel with a link to your message"""
        channel = self.bot.get_channel(
            self.bot.db['mod_channel'][str(ctx.guild.id)])
        desc_text = f"Staff has been pinged in {ctx.channel.mention} [here]({ctx.message.jump_url}) by " \
            f"{ctx.author.mention}."
        if len(ctx.message.content.split()) > 1:
            desc_text += f"\n\nMessage content: {' '.join(ctx.message.content.split()[1:])}"

        emb = utils.green_embed(desc_text)
        notif: Optional[discord.Message] = await channel.send("@here", embed=emb)

        try:
            await ctx.message.add_reaction("📨")
        except (discord.Forbidden, discord.NotFound):
            pass

        if hasattr(self.bot, 'synced_reactions'):
            self.bot.synced_reactions.append((notif, ctx.message))
        else:
            self.bot.synced_reactions = [(notif, ctx.message)]

    @commands.max_concurrency(1, commands.BucketType.channel)
    @commands.max_concurrency(1, commands.BucketType.user)
    @commands.command()
    async def timer(self, ctx, time_left=0):
        """Starts a countdown. The `time_left` offset must be set to 30 seconds or 1, 2, 3, 4, 5 minutes.
        It will update the timer every second."""
        time_left = int(time_left)
        if time_left not in [1, 2, 3, 4, 5, 30]:
            await utils.safe_send(ctx, "Please choose any of the following values to set your timer: \n"
                                  "• Seconds: *30*\n"
                                  "• Minutes: *1*, *2*, *3*, *4* or *5* \n"
                                  "For example: `;timer 5`.")
            return

        if time_left == 30:
            time_str = f"{time_left}s"
        else:  # time is a number of minutes 1-5
            time_str = f"{time_left}min"
            time_left = time_left * 60

        embed = utils.green_embed(f"The countdown of **{time_str}** set up by "
                                  f"{ctx.author.mention} **will start in: 5s**.")
        msg_countdown = await utils.safe_send(ctx, embed=embed)

        for a in range(4, -1, -1):
            await asyncio.sleep(1)
            embed.description = f"The countdown of **{time_str}** set up by {ctx.author.mention} " \
                f"**will start in: {a}s**."
            try:
                await msg_countdown.edit(embed=embed)
            except discord.NotFound:
                return

        await msg_countdown.add_reaction('❌')
        await msg_countdown.add_reaction('↩')
        await msg_countdown.add_reaction('🔟')

        def check_reactions(reaction: discord.Reaction, user: discord.User) -> bool:
            return str(reaction) in '❌↩🔟' and user.id == ctx.author.id and reaction.message.id == msg_countdown.id

        time_left_backup = time_left

        # Countdown:
        aborted = False
        restarted = False
        added_seconds = False
        while time_left:
            mins, secs = divmod(time_left, 60)
            time_left_str = f"{mins}:{secs:02d}"
            if restarted:
                embed_text = f"The countdown of **{time_str}** set up by {ctx.author.mention} **has been restarted**." \
                    f"\n\nTime left: `{time_left_str}`"
            elif added_seconds:
                embed_text = f"The countdown of **{time_str}** set up by {ctx.author.mention} **is already running**!" \
                    f"\n\nTime left: `{time_left_str}`. Ten seconds added!"
            else:  # Normal operation
                embed_text = f"The countdown of **{time_str}** set up by {ctx.author.mention} **is already running**!" \
                    f"\n\nTime left: `{time_left_str}`"

            embed_countdown = utils.green_embed(embed_text)
            try:
                await msg_countdown.edit(embed=embed_countdown)
            except discord.NotFound:
                return

            try:
                reaction_added, _user_react = await self.bot.wait_for("reaction_add", check=check_reactions, timeout=1)
            except asyncio.TimeoutError:
                time_left -= 1  # Restart loop
            else:
                if str(reaction_added) == '❌':
                    print("oops", reaction_added.message.content,
                          reaction_added.message.author)
                    aborted = True
                    time_left = 0

                if str(reaction_added) == "↩":
                    restarted = True

                    try:
                        await msg_countdown.remove_reaction("↩", ctx.author)
                    except (discord.Forbidden, discord.NotFound):
                        pass

                    time_left = time_left_backup

                if str(reaction_added) == "🔟":
                    added_seconds = True

                    try:
                        await msg_countdown.remove_reaction("🔟", ctx.author)
                    except (discord.Forbidden, discord.NotFound):
                        pass

                    time_left = time_left + 10
                    if time_left > 60 * 5:
                        time_left = 60 * 5  # Don't let timer go over 5 mins

        if aborted:
            text_end = f"The countdown of **{time_str}** set up by {ctx.author.mention} **has been aborted**."
        else:
            text_end = f"The countdown of **{time_str}** set up by {ctx.author.mention} **has finished**!\n\nTime out!"

        embed_end = utils.green_embed(text_end)
        embed_end.set_footer(text="Command made by Fede#5370")

        try:
            await msg_countdown.edit(embed=embed_end)
        except discord.NotFound:
            return

        try:
            await msg_countdown.clear_reactions()
        except (discord.Forbidden, discord.NotFound):
            return

    @app_commands.command(name="time")
    @app_commands.describe(time_str="Input a date in any format (example: Jan. 23rd, 2012, 2014 feb 2 9:20am, now, "
                                    "today, ...)")
    @app_commands.choices(format_option=[
        app_commands.Choice(name='Short Time (9:41 PM)', value='t'),
        app_commands.Choice(name='Long Time (9:41:30 PM)', value='T'),
        app_commands.Choice(name='Short Date (2021/06/30)', value='d'),
        app_commands.Choice(name='Long Date (June 30 2021)', value='D'),
        app_commands.Choice(
            name='Short Date+Time (June 30 2021, 9:41 PM)', value='f'),
        app_commands.Choice(
            name='Long Date+Time (Wednesday, June 30, 2021, 9:41 PM)', value='F'),
        app_commands.Choice(
            name='Relative (2 months ago, in an hour, in five years)', value='R'),
    ])
    async def time_fmt(self,
                       itx: discord.Interaction,
                       time_str: str,
                       format_option: app_commands.Choice[str] = 'f') -> None:
        """
        Returns a Discord-formatted date string representing the date you input (defaults to UTC).

        You can input something like "January 23rd, 2014", or also the special keyword "Now" or "Today".
        """
        date = parse(time_str, settings={
                     'TIMEZONE': 'UTC', 'RETURN_AS_TIMEZONE_AWARE': True})
        # if not date.tzinfo:
        #     date = date.replace(tzinfo=timezone.utc)
        if not date:
            await itx.response.send_message("I failed to interpret your date string. Please try again.",
                                            ephemeral=True)
            return

        if isinstance(format_option, str):
            formt = format_option
        else:
            formt = format_option.value

        date_str = f"<t:{int(date.timestamp())}:{formt}>"
        await itx.response.send_message(date_str, ephemeral=True)
        await itx.followup.send(f"`{date_str}`", ephemeral=True)

    @commands.command(hidden=True)
    @commands.check(done_check)
    async def done(self, ctx: commands.Context):
        """Marks a post as done"""
        if not isinstance(ctx.channel, discord.Thread):
            return

        if not isinstance(ctx.channel.parent, discord.ForumChannel):
            return

        if len(ctx.channel.applied_tags or []) == 5:
            await ctx.message.reply("This post has five tags already. Please remove one tag then try "
                                    "to type `;done` again.")
            return

        for tag in ctx.channel.parent.available_tags:
            if str(tag.emoji) == "✅":
                await ctx.channel.add_tags(tag)

        await ctx.message.add_reaction("✅")
        # temporarily lock for one minute to prevent OP from accidentally opening their closed thread
        await ctx.channel.edit(archived=True, locked=True)

    @commands.command()
    @commands.check(doneq_check)
    async def doneq(self, ctx: commands.Context):
        """Posts a text asking if the OP of a forum post is done with their question, prompting them to type `;done`"""
        msg = f"{ctx.channel.owner.mention}\nJust as a reminder, once you're satisfied with the responses you've " \
            f"received in this thread, please type `;done` below this message! Otherwise, if you'd still like to " \
            f"wait for more responses, please feel free to keep this post open."
        try:
            await utils.safe_send(ctx.channel, msg)
        except (discord.Forbidden, discord.HTTPException):
            pass

        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.command(hidden=True)
    @commands.check(lambda ctx: ctx.author.id in [216848576549093376,  # jaleel
                                                  354352443502493706,  # evil
                                                  202995638860906496,  # ryan
                                                  698304824667537458,  # jelemeno
                                                  371093267410059264,  # rize
                                                  765266836434190348,  # alex
                                                  581324505331400733,  # oriana
                                                  523226304640974859,  # yoshi
                                                  1086125464835342386, # resu
                                                  280105220514512896,  # vidis
                                                  ]
                    and ctx.guild.id == SP_SERVER_ID if ctx.guild else False)
    async def admin(self, ctx):
        """Allows chosen users to add/remove admin role"""
        # Current users: Jaleel, Evil, Ryan, Jelly, Rize
        admin_role = ctx.guild.get_role(243854949522472971)
        if admin_role in ctx.author.roles:
            await ctx.author.remove_roles(admin_role)
            await ctx.message.add_reaction('❌')
        else:
            await ctx.author.add_roles(admin_role)
            await ctx.message.add_reaction('✅')

    @commands.command()
    @commands.check(lambda ctx: ctx.author.id in [1042947390077943839, ctx.bot.owner_id])
    async def embed(self, ctx, *, content: str):
        """Sends an embed message based on a json"""
        if not content:
            return
        if not content.startswith("{"):
            return
        await ctx.message.delete()
        try:
            embed_dict = json.loads(content)
            content = embed_dict.get('content', None)
            if 'embeds' in embed_dict:
                embed_dict = embed_dict['embeds']
            if isinstance(embed_dict, list):
                embeds = [discord.Embed.from_dict(e) for e in embed_dict]
            elif isinstance(embed_dict, dict):
                embeds = [discord.Embed.from_dict(embed_dict)]
            else:
                raise TypeError(f"Unknown type: {type(embed_dict)}")
        except Exception as e:
            await ctx.reply(f"Error: {e}")
            return
        await utils.safe_send(ctx.channel, content, embeds=embeds)
        
    @app_commands.command(name="search")
    async def search(self, interaction: discord.Interaction, search_result: str):
        """Dynamically search for a Discord object using Discord auto-complete."""
        # split result at right-most '-'.
        # For example, 'user-name-123123' will be split into 'user-name' and '123'
        split_result = search_result.rsplit("-", 1)
        if len(split_result) != 2:
            await interaction.response.send_message(
                "Could not find a valid search result. Please try again.",
                ephemeral=True
            )
            return
        result_type: str = split_result[0]
        id_int: int = int(split_result[1])
        if result_type == 'member':
            member = interaction.guild.get_member(id_int)
            if member:
                await interaction.response.send_message(
                    member.mention,
                    ephemeral = False,
                    allowed_mentions = discord.AllowedMentions(users=False)
                )
                await interaction.followup.send(member.id)
            else:
                await interaction.response.send_message(
                    f"Member not found: {id_int}",
                    ephemeral = True
                )
        elif result_type == "role":
            role = interaction.guild.get_role(id_int)
            if role:
                await interaction.response.send_message(
                    role.mention,
                    ephemeral = False,
                    allowed_mentions = discord.AllowedMentions(roles=False)
                )
                await interaction.followup.send(role.id)
            else:
                await interaction.response.send_message(
                    f"Role not found: {id_int}",
                    ephemeral = True
                )
        else:
            raise ValueError(f"Unknown result type: {result_type}")

    @search.autocomplete("search_result")
    async def search_autocomplete(
            self,
            interaction: discord.Interaction,
            current: str
    ) -> list[app_commands.Choice[str]]:
        """Auto-complete for the search command."""
        suggestions = []
        
        if not current:
            return []
        
        current = current.lower()
        
        # find members in order of activity in server
        active_members: list[discord.Member] = hf.get_top_server_members(interaction.guild)
        
        active_ids = {m.id for m in active_members}
        inactive_members = [m for m in interaction.guild.members if m.id not in active_ids]
        seen: set[int] = set()
        
        # define new exception for "suggestions list has reached 25 length"
        class ListFull(Exception):
            pass
        
        def with_optional_id(label: str, object_id: int) -> str:
            """Append an object ID to an autocomplete label if it fits Discord's 100-char limit."""
            with_id = f"{label} ({object_id})"
            if len(with_id) <= 100:
                return with_id
            if len(label) <= 100:
                return label
            return label[:97] + "..."

        def append_member_to_list(_member: discord.Member):
            if _member.id in seen:
                return
            if _member.display_name != _member.name:
                display = f"{_member.display_name} ({_member.name})"
            else:
                display = _member.name
            seen.add(_member.id)
            suggestions.append((with_optional_id(f"Member: {display}", _member.id), f'member-{_member.id}'))
            if len(suggestions) == 25:
                raise ListFull

        def append_role_to_list(_role: discord.Role):
            suggestions.append((with_optional_id(f"Role: {_role.name}", _role.id), f'role-{_role.id}'))
            if len(suggestions) == 25:
                raise ListFull

        def build_member_index(members: list[discord.Member]):
            """Build exact/prefix indexes for member names and display names."""
            name_exact: dict[str, list[discord.Member]] = defaultdict(list)
            dname_exact: dict[str, list[discord.Member]] = defaultdict(list)
            name_prefix: list[tuple[str, discord.Member]] = []
            dname_prefix: list[tuple[str, discord.Member]] = []
            for member in members:
                member_name = member.name.lower()
                display_name = member.display_name.lower()
                name_exact[member_name].append(member)
                dname_exact[display_name].append(member)
                name_prefix.append((member_name, member))
                dname_prefix.append((display_name, member))
            return name_exact, dname_exact, name_prefix, dname_prefix

        active_name_exact, active_dname_exact, active_name_prefix, active_dname_prefix = build_member_index(active_members)
        inactive_name_exact, inactive_dname_exact, inactive_name_prefix, inactive_dname_prefix = build_member_index(inactive_members)

        def match_exact(member_index: dict[str, list[discord.Member]]):
            for member in member_index.get(current, []):
                append_member_to_list(member)

        def match_prefix(member_index: list[tuple[str, discord.Member]]):
            for name, member in member_index:
                if name.startswith(current):
                    append_member_to_list(member)

        def populate_suggestions_list():
            # member names: full match
            # active members
            match_exact(active_name_exact)
            match_exact(active_dname_exact)
            # inactive members
            match_exact(inactive_name_exact)
            match_exact(inactive_dname_exact)
                
            # active member names: beginning match
            match_prefix(active_name_prefix)
            match_prefix(active_dname_prefix)
            
            # inactive members: beginning name match
            match_prefix(inactive_name_prefix)
            match_prefix(inactive_dname_prefix)
            
            # roles
            for role in interaction.guild.roles:
                if current in role.name.lower():
                    append_role_to_list(role)
        
        try:
            populate_suggestions_list()
        except ListFull:
            pass
        results = [(name, value) for name, value in suggestions]
        choices = [app_commands.Choice(name=name, value=value) for name, value in results[:25]]
        return choices
    

async def setup(bot):
    # The control socket reloads this extension and leaves its dependencies cached.
    importlib.reload(role_members)
    await bot.add_cog(General(bot))
