import asyncio
import re
import os
from collections import Counter
from contextlib import nullcontext
from functools import partial
from typing import Optional, List, Union
from datetime import timedelta, datetime, timezone

import discord
from discord import app_commands, Interaction
from discord.ext import commands
from cogs.utils.BotUtils import bot_utils as utils
from .utils import helper_functions as hf
from .utils import ciri
from .utils import views as view_utils

dir_path = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

SP_SERV_ID = 243838819743432704
JP_SERVER_ID = 189571157446492161
CH_SERV_ID = 266695661670367232
SP_TRIAL_ROLE_ID = 591745589054668817
SP_SERVER_STAFF_ROLE_ID = 258819531193974784
BANH_BURST_WINDOW = timedelta(minutes=1)
BANH_ACTIVITY_WINDOW = timedelta(hours=24)


class Submod(commands.Cog):
    """Help"""
    
    def __init__(self, bot):
        self.bot: commands.Bot = bot
    
    async def cog_check(self, ctx):
        if not ctx.guild:
            return
        if str(ctx.guild.id) not in self.bot.db[
            'mod_channel'] and ctx.command.name != 'set_mod_channel':
            # ignore if it's the help command
            if not ctx.message.content.endswith("help"):
                await utils.safe_send(ctx, "Please set a mod channel using `;set_mod_channel`.")
            return
        return True
    
    #
    # @commands.command(hidden=True)
    # @commands.bot_has_permissions(embed_links=True, ban_members=True)
    # @hf.is_submod()
    # async def old_ban(self, ctx, *, args: str):
    #     """Bans a user.  Usage: `;ban <list of users> [time #y#d#h] [reason]`
    #     Examples:
    #     - `;ban @Ryry013 being mean`
    #     - `;ban @Abelian 2d3h specify a time for a temporary ban`
    #     - `;ban 2d3h @Abelian swapping time and user mention`
    #     - `;ban 202995638860906496 414873201349361664 specify multiple IDs`
    #
    #     Helpers on Sp-En server can ban users within an hour after they join the server.
    #     """
    #     if not args:
    #         await utils.safe_send(ctx, ctx.command.help)
    #         return
    #
    #     # Here is the shortcut setter for the context menu ban command.
    #     # If this is triggered, the ban command should skip all printed confirmations and questions and just
    #     # skip straight to the banning
    #     # The arg will either be ⁣⁣delete or ⁣⁣keep__ with underscores to keep them the same length
    #     if '⁣⁣delete' in args:
    #         slash = True
    #         delete = 1
    #         args = re.sub(r'⁣⁣delete ?', '', args)
    #     elif '⁣⁣keep__' in args:
    #         slash = True
    #         delete = 0
    #         args = re.sub(r'⁣⁣keep__ ?', '', args)
    #     else:
    #         slash = False
    #         delete = 0
    #
    #     args = hf.args_discriminator(args)
    #
    #     user_ids = args.user_ids
    #     reason = args.reason
    #     length = args.length
    #     time_string = args.time_string
    #
    #     targets: List[discord.Member] = []
    #     for user_id in user_ids:
    #         target: Union[discord.User, discord.Member, None] = await utils.member_converter(ctx, user_id)
    #         if target:
    #             targets.append(target)
    #         else:
    #             # Check users who have recently left the server
    #             try:
    #                 recently_removed = self.bot.recently_removed_members[str(ctx.guild.id)]
    #                 id_to_member_dict: dict[int: discord.Member] = {m.id: m for m in recently_removed}
    #                 if user_id in id_to_member_dict:  # target is an ID
    #                     targets.append(id_to_member_dict[user_id])
    #                     continue
    #             except KeyError:
    #                 pass
    #
    #             # Try manually fetching an ID through an API call
    #             try:
    #                 target = await self.bot.fetch_user(user_id)
    #                 if target:
    #                     targets.append(target)
    #                     continue
    #                 else:
    #                     await utils.safe_send(ctx, f"I could not find the user {user_id}.")
    #             except discord.NotFound:
    #                 await utils.safe_send(ctx, f"I could not find the user {user_id}.")
    #             except ValueError:
    #                 await utils.safe_send(ctx, f"I could not find the user {user_id}.")
    #
    #     if not targets:
    #         await utils.safe_send(ctx, "I couldn't resolve any users to ban. Please check the IDs you gave again.")
    #         return
    #
    #     if not reason:
    #         reason = '(no reason given)'
    #
    #     # this memorial exists to forever remember the robot head, may you rest in peace ['_']
    #     # this comment exists to wonder what the hell the robot head was...
    #     for target in targets.copy():
    #         if hasattr(target, "joined_at"):  # will be false if the user is not in the server
    #             joined_at = discord.utils.utcnow() - target.joined_at
    #         else:
    #             joined_at = timedelta(hours=25)  # arbitrarily bigger than 24 to fail the conditional
    #
    #         # check if top role of target user is higher than Rai
    #         if hasattr(target, "top_role"):
    #             if target.top_role > ctx.guild.me.top_role:
    #                 await utils.safe_send(ctx,
    #                                    f"I won't be able to ban {str(target)} as their top role is higher than mine.")
    #                 targets.remove(target)
    #                 continue
    #
    #         # Allow server helpers on Spanish/JP server to ban users who joined within last 60 minutes
    #         perms = False
    #         if hf.admin_check(ctx):
    #             perms = True
    #         else:
    #             if joined_at < timedelta(hours=24):
    #                 if ctx.guild.id == JP_SERVER_ID:
    #                     jp_staff_role = 543721608506900480
    #                     if ctx.guild.get_role(jp_staff_role) in ctx.author.roles:
    #                         perms = True
    #                 elif ctx.guild.id == SP_SERV_ID:
    #                     sp_server_helper_role = 258819531193974784
    #                     if ctx.guild.get_role(sp_server_helper_role) in ctx.author.roles:
    #                         perms = True
    #
    #         if not perms:
    #             raise commands.MissingPermissions(['ban_members'])
    #
    #     if not targets:
    #         return
    #
    #     # Start constructing embed to send to user
    #     em = discord.Embed(title=f"You've been banned from {ctx.guild.name}")
    #     if length:
    #         em.description = f"You will be unbanned automatically at {time_string} " \
    #                          f"(in {length[0]} days and {length[1]} hours)"
    #     else:
    #         em.description = "This ban is indefinite."
    #     silent = False
    #     if reason != '(no reason given)':
    #         if '-silent' in reason or '-s' in reason:
    #             silent = True
    #             reason = reason.replace('-silent ⁣', '').replace('-s ', '')
    #             reason = '⁣' + reason  # a reason starting with a no width space signifies a silent ban
    #         if '-c' in reason:
    #             reason = '⠀' + reason  # invisible space = crosspost
    #         if noappeal := '-noappeal' in reason:
    #             reason = reason.replace('-noappeal', '')
    #         em.add_field(name="Reason:", value=reason)
    #
    #         # If the current guild is in Modbot's appeals server, add a field for the link to that server
    #         # so users can appeal their bans
    #         ban_appeal_server: discord.Guild = self.bot.get_guild(985963522796183622)
    #         ban_appeal_server_invite_link = "https://discord.gg/pnHEGPah8X"
    #         if ban_appeal_server:
    #             if discord.utils.get(ban_appeal_server.text_channels, topic=str(ctx.guild.id)):
    #                 if not noappeal:
    #                     em.add_field(name="Server for appealing your ban", value=ban_appeal_server_invite_link,
    #                                  inline=False)
    #                 else:
    #                     em.add_field(name="Server for appealing your ban", value="This ban can not be appealed.",
    #                                  inline=False)
    #     if not slash:
    #         await utils.safe_send(ctx, f"You are about to ban {', '.join([t.mention for t in targets])}: ", embed=em)
    #     msg2 = "Do you wish to continue?  Options:\n" \
    #            "⠀・ `Yes` Silently ban the user\n" \
    #            "⠀・ `Send` Ban the user and send them the above notification\n" \
    #            "⠀・ `No` Cancel the ban\n" \
    #            "⠀・ Add `delete` or `del` to delete last 24 hours of messages (example `send del`)\n" \
    #            "⠀*(Cancel this ban and add `-noappeal` to your ban reason to prevent users from appealing their ban)*\n"
    #
    #     あれ = self.bot.get_guild(257984339025985546)
    #     if あれ:
    #         if ctx.author in あれ.members:
    #             try:
    #                 if 'crosspost' in self.bot.db['bans'][str(ctx.guild.id)]:
    #                     if not reason.startswith('⁣') and str(ctx.guild.id) in self.bot.db['bans']:  # no width space
    #                         if self.bot.db['bans'][str(ctx.guild.id)]['crosspost']:
    #                             # crosspost_check = 1  # to cancel crosspost
    #                             msg2 += "⠀・ `Yes/Send -s` Do not crosspost this ban"
    #                     if not reason.startswith('⠀') and str(ctx.guild.id) in self.bot.db['bans']:  # invisible space
    #                         if not self.bot.db['bans'][str(ctx.guild.id)]['crosspost']:
    #                             # crosspost_check = 2  # to specially crosspost
    #                             msg2 += "⠀・ `Yes/Send -c` Specially crosspost this ban"
    #             except KeyError:
    #                 pass
    #
    #     if not slash:
    #         msg2 = await utils.safe_send(ctx, msg2)
    #
    #         try:
    #             msg = await self.bot.wait_for('message',
    #                                           timeout=40.0,
    #                                           check=lambda x: x.author == ctx.author and
    #                                           x.content.casefold()[:4] in ['yes', 'yes ', 'no', 'send'])
    #         except asyncio.TimeoutError:
    #             try:
    #                 await msg2.delete()
    #             except (discord.Forbidden, discord.NotFound):
    #                 pass
    #             await utils.safe_send(ctx, "Timed out.  Canceling ban.")
    #             return
    #         content = msg.content.casefold()
    #         if content == 'no':
    #             try:
    #                 await msg2.delete()
    #             except (discord.Forbidden, discord.NotFound):
    #                 pass
    #             await utils.safe_send(ctx, "Canceling ban")
    #             return
    #
    #         try:
    #             await msg2.delete()
    #         except (discord.Forbidden, discord.NotFound):
    #             pass
    #
    #         if 'delete' in content or 'del' in content:
    #             delete = 1
    #         else:
    #             delete = 0
    #     else:  # if slash command
    #         content = 'send'
    #
    #     author_tag = f"*by* {ctx.author.mention} ({ctx.author.name})\n**Reason:** "
    #     text = f"{author_tag}{reason}"
    #     if len(text) > 512:
    #         await utils.safe_send(ctx, f"Discord only allows bans with a length of __512 characters__. With my included "
    #                                 f"author tag, you are allowed __{512 - len(author_tag)} characters__. Please reduce the "
    #                                 f"length of your ban message by __{len(text) - 512} characters__. \n\nAlternatively, "
    #                                    f"consider sending the full length of the ban text as a separate warning "
    #                                    f"immediately before the ban itself if reducing characters would be difficult.")
    #         return
    #
    #     if content.endswith('-s'):  # these will be parsed in the on_member_ban event in logger.py
    #         text = '⁣' + text
    #     if content.endswith('-c'):
    #         text = '⠀' + text
    #
    #     # check all targets for flags
    #     # 1. await hf.unusual_dm_activity(guildid, targetid) --> Optional[datetime]
    #     # 2. target.public_flags.spammer --> bool  # Flagged for potential spamming activities
    #     flags = {}
    #     any_flags = False
    #     for target in targets:
    #         flag_one = bool(await hf.suspected_spam_activity_flag(ctx.guild.id, target.id))
    #         flag_two = bool(await hf.excessive_dm_activity(ctx.guild.id, target.id))
    #         if flag_one or flag_two:
    #             any_flags = True
    #         flags[target.id] = (flag_one, flag_two)
    #
    #     successes = []
    #     for target in targets:
    #         if 'send' in content:
    #             try:
    #                 await utils.safe_send(target, embed=em)
    #             except discord.Forbidden:
    #                 await utils.safe_send(ctx, f"{target.mention} has PMs disabled so I didn't send the notification.")
    #
    #         try:
    #             await ctx.guild.ban(target, reason=text, delete_message_seconds=delete*60*60*24)
    #             successes.append(target)
    #         except discord.Forbidden:
    #             await utils.safe_send(ctx, f"I couldn't ban {target.mention}. They're probably above me in the role list.")
    #             continue
    #
    #         if length:
    #             config = self.bot.db['bans'].setdefault(str(ctx.guild.id),
    #                                                     {'enable': False, 'channel': None, 'timed_bans': {}})
    #             timed_bans = config.setdefault('timed_bans', {})
    #             timed_bans[str(target.id)] = time_string
    #
    #         if length:
    #             length_str = f"{length[0]}d{length[1]}h"
    #         else:
    #             length_str = None
    #         if reason.startswith("*by*"):
    #             reason = reason.replace(f"*by* {ctx.author.mention} ({ctx.author.name})\n**Reason:** ", '')
    #         modlog_entry = hf.ModlogEntry(event="Ban", user=target,
    #                                       guild=ctx.guild, ctx=ctx,
    #                                       length=length_str, reason=reason,
    #                                       silent=silent)
    #         modlog_entry.add_to_modlog()
    #
    #     if not any_flags:  # simple message
    #         conf = f"Successfully banned {', '.join([member.mention for member in successes])}"
    #     else:
    #         conf = f"Successfully banned the following users:\n"
    #         for member in successes:
    #             if flags[member.id][0] and not flags[member.id][1]:
    #                 conf += f"- {member.mention} ***(Was flagged for suspected spam activity)***\n"
    #             elif not flags[member.id][0] and flags[member.id][1]:
    #                 conf += f"- {member.mention} ***(Was flagged for excessive DMs at one point)***\n"
    #             elif flags[member.id][0] and flags[member.id][1]:
    #                 conf += (f"- {member.mention} ***(Was flagged for both excessive DM activity "
    #                          f"and potential spamming activities)***\n")
    #             else:
    #                 conf += f"- {member.mention}\n"
    #         conf += f"-# ||<@{self.bot.owner_id}>||\n"
    #
    #     await utils.safe_send(ctx, conf)
    
    class BanConfirmationView(utils.RaiView):
        def __init__(self,
                     targets: list[Union[discord.User, discord.Member]],
                     reason: str,
                     length: list[int],
                     time_string: str,
                     delete_message_seconds: int = 0,
                     appeal: bool = True,
                     ctx: Union[discord.Interaction, commands.Context] = None):
            super().__init__(timeout=60)
            self.targets = targets
            self.reason = reason
            self.delete_message_seconds = delete_message_seconds
            self.length = length
            self.time_string = time_string
            self.appeal = appeal
            self.ctx = ctx
            self.silent = None
            self.confirmed = None
            self.command_caller = ctx.author if isinstance(ctx, commands.Context) \
                else ctx.user  # Store the command caller
        
        async def interaction_check(self, interaction: Interaction) -> bool:
            if interaction.user == self.command_caller:
                return True
            else:
                await interaction.response.send_message(
                    "Only the person who initiated the ban can interact with this.",
                    ephemeral=True)
                return False
        
        def get_embed(self) -> discord.Embed:
            """The embed that will be sent to the user"""
            emb = discord.Embed(
                title=f"You've been banned from {self.ctx.guild.name}")
            if self.length:
                emb.description = f"You will be unbanned automatically at {self.time_string} " \
                                  f"(in {self.length[0]} days and {self.length[1]} hours)"
            else:
                emb.description = "This ban is indefinite."
            
            emb.add_field(name="Reason:", value=self.reason)
            
            if self.appeal:
                ban_appeal_server: discord.Guild = self.ctx.bot.get_guild(
                    985963522796183622)
                ban_appeal_server_invite_link = "https://discord.gg/pnHEGPah8X"
                if ban_appeal_server:
                    if discord.utils.get(ban_appeal_server.text_channels,
                                         topic=str(self.ctx.guild.id)):
                        emb.add_field(name="Server for appealing your ban",
                                      value=ban_appeal_server_invite_link,
                                      inline=False)
            else:
                # say an appeal will not be possible
                emb.add_field(
                    name="Appeal", value="This ban can not be appealed.", inline=False)
            
            return emb
        
        def get_message_content(self) -> str:
            """The content for moderators to see describing the ban above the embed"""
            content = f"You are about to ban: **{'**, **'.join([t.mention for t in self.targets])}**\n"
            if self.delete_message_seconds:
                content += (f"- __Messages will be deleted__ from the last "
                            f"{self.delete_message_seconds // 60 // 60} hours .\n")
            
            return content
        
        async def handle_response(self, interaction: discord.Interaction, confirmed: bool):
            # noinspection PyUnresolvedReferences
            await interaction.response.defer(thinking=False)
            self.confirmed = confirmed
            self.stop()
        
        @discord.ui.button(label="Ban (Send DM)", style=discord.ButtonStyle.green, row=1)
        async def dm_confirm_button(self, interaction: discord.Interaction, _: discord.ui.Button):
            self.silent = False
            await self.handle_response(interaction, True)
        
        @discord.ui.button(label="Ban (Silent)", style=discord.ButtonStyle.green, row=1)
        async def silent_confirm_button(self, interaction: discord.Interaction,
                                        _: discord.ui.Button):
            self.silent = True
            await self.handle_response(interaction, True)
        
        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.red, row=1)
        async def cancel_button(self, interaction: discord.Interaction, _: discord.ui.Button):
            await self.handle_response(interaction, False)
        
        @discord.ui.button(label="Toggle Delete Messages", style=discord.ButtonStyle.blurple, row=2)
        async def toggle_delete_button(self, interaction: discord.Interaction,
                                       button: discord.ui.Button):
            self.delete_message_seconds = 24 * 60 * \
                                          60 if self.delete_message_seconds == 0 else 0
            button.style = discord.ButtonStyle.blurple if not self.delete_message_seconds else discord.ButtonStyle.red
            # noinspection PyUnresolvedReferences
            await interaction.response.edit_message(content=self.get_message_content(),
                                                    embed=self.get_embed(),
                                                    view=self)
        
        @discord.ui.button(label="Toggle Appeal", style=discord.ButtonStyle.blurple, row=2)
        async def toggle_appeal_button(self, interaction: discord.Interaction,
                                       button: discord.ui.Button):
            self.appeal = not self.appeal
            button.style = discord.ButtonStyle.blurple if self.appeal else discord.ButtonStyle.red
            # noinspection PyUnresolvedReferences
            await interaction.response.edit_message(content=self.get_message_content(),
                                                    embed=self.get_embed(),
                                                    view=self)
    
    @discord.app_commands.command(name="ban", description="Ban a user from the server.")
    @app_commands.describe(reason="The reason for the ban",
                           member="The user to ban", member_id="The ID of the user to ban",
                           member_two="The user to ban", member_id_two="The ID of the user to ban",
                           member_three="The user to ban",
                           member_id_three="The ID of the user to ban",
                           member_four="The user to ban",
                           member_id_four="The ID of the user to ban")
    @commands.bot_has_permissions(ban_members=True)
    @commands.has_permissions(ban_members=True)
    @app_commands.default_permissions()
    @app_commands.guilds(SP_SERV_ID)
    async def slash_cmd_ban(self,
                            interaction: discord.Interaction,
                            reason: str = "No reason provided",
                            member: discord.Member = None,
                            member_id: str = None,
                            member_two: discord.Member = None,
                            member_id_two: str = None,
                            member_three: discord.Member = None,
                            member_id_three: str = None,
                            member_four: discord.Member = None,
                            member_id_four: str = None, ):
        """Pass arguments received into the ban command."""
        ctx = await commands.Context.from_interaction(interaction)
        members = ' '.join(
            [m.mention for m in [member, member_two, member_three, member_four] if m])
        member_ids = ' '.join(
            i for i in [member_id, member_id_two, member_id_three, member_id_four] if i)
        if not members and not member_ids:
            await interaction.response.send_message("You must provide at least one user to ban.",
                                                    ephemeral=True)
            return
        await interaction.response.send_message("Starting ban process...", ephemeral=True)
        await self.prefix_cmd_ban(ctx, args_in=f"{members} {member_ids} {reason}")
    
    @commands.command(name="ban")
    @commands.bot_has_permissions(ban_members=True)
    @hf.is_submod()
    async def prefix_cmd_ban(self, ctx: Union[commands.Context, discord.Interaction], *,
                             args_in: str):
        if await ciri.redirect(ctx, "ban", args_in):
            return
        args = hf.args_discriminator(args_in)
        
        user_ids = args.user_ids
        reason = args.reason
        length = args.length
        time_string = args.time_string
        
        targets: list[discord.Member] = []
        for user_id in user_ids:
            target: discord.User | discord.Member| None = await utils.member_converter(ctx, user_id)
            if target:
                targets.append(target)
            else:
                # Check users who have recently left the server
                try:
                    recently_removed = self.bot.recently_removed_members[str(
                        ctx.guild.id)]
                    id_to_member_dict: dict[int: discord.Member] = {
                        m.id: m for m in recently_removed}
                    if user_id in id_to_member_dict:  # target is an ID
                        targets.append(id_to_member_dict[user_id])
                        continue
                except KeyError:
                    pass
                
                # Try manually fetching an ID through an API call
                try:
                    target = await self.bot.fetch_user(user_id)
                    if target:
                        targets.append(target)
                        continue
                    else:
                        await utils.safe_send(ctx, f"I could not find the user {user_id}.")
                except discord.NotFound:
                    await utils.safe_send(ctx, f"I could not find the user {user_id}.")
                except ValueError:
                    await utils.safe_send(ctx, f"I could not find the user {user_id}.")
        
        if not targets:
            await utils.safe_send(ctx, "I couldn't resolve any users to ban. "
                                       "Please check the IDs you gave again.")
            return
        
        # check permissions for target, and also the person calling the command
        for target in targets.copy():
            if hasattr(target, "joined_at"):  # will be false if the user is not in the server
                joined_at = discord.utils.utcnow() - target.joined_at
            else:
                # arbitrarily bigger than 30 days to fail the conditional
                joined_at = timedelta(days=31)
            
            # check if top role of target user is higher than Rai
            if hasattr(target, "top_role"):
                if target.top_role > ctx.guild.me.top_role:
                    await utils.safe_send(ctx,
                                          f"I won't be able to ban {str(target)} "
                                          f"as their top role is higher than mine.")
                    targets.remove(target)
                    continue
            
            # Allow server helpers on Spanish/JP server to
            # ban users who joined within the last month
            perms = False
            if hf.admin_check(ctx):
                perms = True
            else:
                if joined_at < timedelta(days=30):
                    if ctx.guild.id == JP_SERVER_ID:
                        jp_staff_role = 543721608506900480
                        if ctx.guild.get_role(jp_staff_role) in ctx.author.roles:
                            perms = True
                    elif ctx.guild.id == SP_SERV_ID:
                        sp_server_helper_role = 258819531193974784
                        if ctx.guild.get_role(sp_server_helper_role) in ctx.author.roles:
                            perms = True
            
            if not perms:
                raise commands.MissingPermissions(['ban_members'])
        
        if not targets:
            return
        
        author_tag = f"*by* {ctx.author.mention} ({ctx.author.name})\n**Reason:** "
        # this will only be used in the internal discord ban reason
        ban_reason = f"{author_tag}{reason}"
        if len(ban_reason) > 512:
            msg = (f"Discord only allows bans with a length of __512 characters__. "
                   f"With my included author tag, you are allowed __{512 - len(author_tag)} "
                   f"characters__. Please reduce the "
                   f"length of your ban message by __{len(ban_reason) - 512} characters__. "
                   f"\n\nAlternatively, "
                   f"consider sending the full length of the ban text as a separate warning "
                   f"immediately before the ban itself if reducing characters would be difficult.")
            await utils.safe_send(ctx, msg)
            return
        
        view = self.BanConfirmationView(
            targets, reason, length=length, time_string=time_string, ctx=ctx)
        confirmation_msg = await ctx.send(content=view.get_message_content(),
                                          embed=view.get_embed(), view=view)
        await view.wait()  # wait for response to view to complete
        
        flags = {}
        any_flags = False
        edit_state = None
        clear_pending_edit = None
        if view.confirmed:
            successes = []
            failures = []
            for target in targets:
                if not view.silent:
                    try:
                        await utils.safe_send(target, embed=view.get_embed())
                    except discord.Forbidden:
                        await utils.safe_send(ctx, f"The user {target.mention} has "
                                                   f"DMs blocked. Defaulting to silent ban.")
                if len(user_ids) == len(targets) == 1:
                    embed = discord.Embed(
                        title="Ban Successful", description=f"Successfully banned {target.mention}",
                        color=0x00FF00, timestamp=discord.utils.utcnow(),
                    )
                    embed.add_field(name="Reason", value=reason, inline=False)
                    if length:
                        embed.add_field(name="Temporary ban length", value=f"{length[0]}d{length[1]}h")
                    embed.set_footer(text=f"Banned by {ctx.author} ({ctx.author.id})")
                    helper_role_id = None
                    if getattr(target, "joined_at", None) and \
                            discord.utils.utcnow() - target.joined_at < timedelta(days=30):
                        helper_role_id = {
                            JP_SERVER_ID: 543721608506900480,
                            SP_SERV_ID: 258819531193974784,
                        }.get(ctx.guild.id)
                    edit_state = view_utils.BanLogEditState(
                        base_embed=embed, current_reason=reason, helper_role_id=helper_role_id,
                    )
                    clear_pending_edit = view_utils.register_pending_ban_edit(
                        self.bot, ctx.guild.id, target.id, edit_state,
                    )

                # Capture the timeout before the ban removes the member from the guild.
                was_muted = hf.is_muted(ctx.guild, target)
                # The event logger waits until the ban result and saved record are ready.
                async with edit_state.lock if edit_state is not None else nullcontext():
                    try:
                        await ctx.guild.ban(target, reason=ban_reason,
                                            delete_message_seconds=view.delete_message_seconds)
                        successes.append(target)
                    except Exception as e:
                        if clear_pending_edit is not None:
                            clear_pending_edit()
                        await utils.safe_send(ctx, f"I couldn't ban {target.mention}: `{e}`")
                        failures.append(target)
                    else:
                        # Preserve the mute history if Discord rejects the ban.
                        if was_muted:
                            hf.remove_last_mute_log(ctx.guild, target)

                        # calculate length of temporary ban
                        if length:
                            default_config = {'enable': False, 'channel': None, 'timed_bans': {}}
                            config = self.bot.db['bans'].setdefault(str(ctx.guild.id), default_config)
                            timed_bans = config.setdefault('timed_bans', {})
                            timed_bans[str(target.id)] = time_string
                        else:
                            # if the user was already scheduled to be unbanned at some point,
                            # delete the entry, changing it to a permanent ban
                            try:
                                g_id = str(ctx.guild.id)
                                if str(target.id) in self.bot.db['bans'][g_id]['timed_bans']:
                                    del self.bot.db['bans'][g_id]['timed_bans'][str(target.id)]
                            except KeyError:
                                pass
                    
                        # format length string and add to modlog
                        if length:
                            length_str = f"{length[0]}d{length[1]}h"
                        else:
                            length_str = None
                        if reason.startswith("*by*"):
                            reason = reason.replace(
                                f"*by* {ctx.author.mention} ({ctx.author.name})\n**Reason:** ", '')
                        modlog_entry = hf.ModlogEntry(event="Ban", user=target,
                                                      guild=ctx.guild, ctx=ctx,
                                                      length=length_str, reason=reason,
                                                      silent=view.silent)
                        modlog_entry.add_to_modlog()
                        if edit_state is not None:
                            edit_state.modlog_entry = modlog_entry
                            edit_state.current_reason = reason
                            edit_state.base_embed.set_field_at(0, name="Reason", value=reason, inline=False)

                        # check for user account flags
                        flag_one = bool(await hf.suspected_spam_activity_flag(ctx.guild.id, target.id))
                        flag_two = bool(await hf.excessive_dm_activity(ctx.guild.id, target.id))
                        if flag_one or flag_two:
                            any_flags = True
                        flags[target.id] = (flag_one, flag_two)
            
            # check for if any of the users have flags for spamming or excessive DM activity
            if successes:
                if any_flags:
                    flag_msg = "The following users were flagged for potential spamming or excessive DM activity:\n"
                    for member in successes:
                        if flags[member.id][0] and not flags[member.id][1]:
                            flag_msg += f"- {member.mention} ***(Was flagged for suspected spam activity)***\n"
                        elif not flags[member.id][0] and flags[member.id][1]:
                            flag_msg += f"- {member.mention} ***(Was flagged for excessive DMs at one point)***\n"
                        elif flags[member.id][0] and flags[member.id][1]:
                            flag_msg += (
                                f"- {member.mention} ***(Was flagged for both excessive DM activity "
                                f"and potential spamming activities)***\n")
                    flag_msg += f"-# ||<@{self.bot.owner_id}>||\n"
                    try:
                        await confirmation_msg.reply(flag_msg)
                    except discord.NotFound:
                        await ctx.send(flag_msg)
                
                embed = discord.Embed(
                    title="Ban Successful",
                    description=f"Successfully banned {', '.join(user.mention for user in successes)}",
                    color=0x00FF00
                )
                if failures:
                    embed.add_field(
                        name="Failed to Ban",
                        value=", ".join(user.mention for user in failures),
                        inline=False)
                if edit_state is not None:
                    async with edit_state.lock:
                        edit_view = view_utils.BanLogEditView(
                            state=edit_state, modal_title="Edit Ban Reason",
                        )
                        try:
                            await confirmation_msg.edit(
                                content=None, embed=edit_state.base_embed, view=edit_view,
                            )
                        except discord.NotFound:
                            edit_view.stop()
                        else:
                            edit_view.message = confirmation_msg
                else:
                    try:
                        await confirmation_msg.edit(embed=embed, view=None)
                    except discord.NotFound:
                        pass
                
                return
        
        embed = discord.Embed(
            title="Ban Cancelled",
            description="The ban operation was cancelled.",
            color=0xFFA500
        )
        try:
            await confirmation_msg.edit(content=None, embed=embed, view=None)
        except discord.NotFound:
            pass
    
    # ==================== Ban Hacked ====================

    @discord.app_commands.command(name="banh",
                                  description="Ban a user as a hacked account (immediate, no confirmation).")
    @app_commands.describe(member="The user to ban", member_id="The ID of the user to ban")
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @app_commands.default_permissions()
    @app_commands.guilds(SP_SERV_ID)
    async def slash_cmd_banh(self,
                             interaction: discord.Interaction,
                             member: discord.Member = None,
                             member_id: str = None):
        """Slash command version of banh."""
        if member is None and not re.fullmatch(r'[0-9]{17,20}', (member_id or '').strip()):
            await interaction.response.send_message("Provide a server member or a valid user ID.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        ctx = await commands.Context.from_interaction(interaction)
        user_id = member.id if member else int(member_id)
        await self._ban_hacked_accounts(ctx, [user_id])

    @commands.command(name="banh")
    @commands.bot_has_permissions(ban_members=True)
    async def prefix_cmd_banh(self, ctx: commands.Context, *, args_in: str):
        """Bans a user as a hacked account. Sends them instructions to secure their account,
        bans immediately (no confirmation), and deletes 1 day of messages.

        Usage: `;banh <user or ID>`"""
        if await ciri.redirect(ctx, "ban", f"{args_in} -d 1 {hf.HACKED_ACCOUNT_BAN_REASON}"):
            return
        args = hf.args_discriminator(args_in)
        if not args.user_ids:
            await utils.safe_send(ctx, "Please provide at least one user ID to ban.")
            return

        if args.reason:
            await utils.safe_send(ctx, "`;banh` uses a fixed hacked-account reason and doesn't "
                                       "accept extra text. Use `;ban` for a custom reason.")
            return

        await self._ban_hacked_accounts(ctx, args.user_ids)

    def _spanish_banh_denial(self, ctx: commands.Context, target: discord.Member | discord.User) -> str | None:
        now = discord.utils.utcnow()
        joined_at = getattr(target, 'joined_at', None)
        if joined_at and timedelta(0) <= now - joined_at <= timedelta(days=7):
            return None

        queue = getattr(self.bot, 'message_queue', None)
        guild_stats = self.bot.stats.get(str(ctx.guild.id), {})
        message_stats = guild_stats.get('messages')
        if queue is None or not guild_stats.get('enable') or not isinstance(message_stats, dict):
            return "I couldn't verify the user's recent messages and activity stats. Ask a moderator to review the ban."

        earliest_id = discord.utils.time_snowflake(now - BANH_ACTIVITY_WINDOW)
        latest_id = discord.utils.time_snowflake(now, high=True)
        burst = {
            message.id: message.created_at for message in queue.find(author_id=target.id, guild_id=ctx.guild.id)
            if earliest_id <= message.id <= latest_id
        }
        if len(burst) < 2 or max(burst.values()) - min(burst.values()) > BANH_BURST_WINDOW:
            return ("I couldn't verify a single one-minute burst in this user's past 24 hours. "
                    "Ask a moderator to review the ban.")

        # Match each UTC day against the retained stats so an evicted message cannot count as inactivity.
        burst_counts = Counter(timestamp.strftime('%Y%m%d') for timestamp in burst.values())
        user_id = str(target.id)
        recorded_counts = Counter({
            day: sum(authors.get(user_id, {}).get('channels', {}).values())
            for day, authors in message_stats.items()
        })
        if recorded_counts != burst_counts:
            return ("This user's cached burst doesn't account for their retained message stats. "
                    "Ask a moderator to review the ban.")
        return None

    async def _ban_hacked_accounts(self, ctx: commands.Context, user_ids: list[int]):
        send = partial(utils.safe_send, ctx, ephemeral=True) if ctx.interaction else partial(utils.safe_send, ctx)
        admin = hf.admin_check(ctx)
        spanish_staff = ctx.guild.id == SP_SERV_ID and any(
            role.id in (SP_TRIAL_ROLE_ID, SP_SERVER_STAFF_ROLE_ID) for role in ctx.author.roles
        )
        japanese_staff = (ctx.guild.id == JP_SERVER_ID
                          and ctx.guild.get_role(543721608506900480) in ctx.author.roles
                          and hf.submod_check(ctx))
        if not (admin or spanish_staff or japanese_staff):
            await send("You don't have permission to use this command.")
            return

        hacked_reason = hf.HACKED_ACCOUNT_BAN_REASON
        author_tag = f"*by* {ctx.author.mention} ({ctx.author.name})\n**Reason:** "
        ban_reason = f"{author_tag}{hacked_reason}"

        successes = []
        failures = []

        for user_id in user_ids:
            # Resolve the user
            target = ctx.guild.get_member(user_id)
            if not target:
                try:
                    target = await ctx.guild.fetch_member(user_id)
                except discord.NotFound:
                    try:
                        target = await self.bot.fetch_user(user_id)
                    except (discord.NotFound, ValueError):
                        await send(f"Could not find user {user_id}.")
                        failures.append(str(user_id))
                        continue

            # Permission check: can't ban someone with a higher role than Rai
            if hasattr(target, "top_role") and target.top_role > ctx.guild.me.top_role:
                await send(f"I can't ban {target} — their top role is higher than mine.")
                failures.append(str(target))
                continue

            if not admin and spanish_staff:
                denial = self._spanish_banh_denial(ctx, target)
                if denial:
                    await send(denial)
                    continue
            if not admin and japanese_staff:
                joined_at = getattr(target, 'joined_at', None)
                if not joined_at or discord.utils.utcnow() - joined_at >= timedelta(days=30):
                    raise commands.MissingPermissions(['ban_members'])

            # DM the user the hacked account instructions before banning;
            # after the ban, a DM is only deliverable if a mutual server remains
            silent = False
            embed = discord.Embed(
                title=f"You've been banned from {ctx.guild.name}",
                description=hacked_reason,
                color=discord.Color.blue()
            )
            try:
                await target.send(embed=embed)
            except discord.HTTPException:
                silent = True

            # Ban with 1 day message deletion
            try:
                await ctx.guild.ban(target, reason=ban_reason,
                                    delete_message_seconds=86400)
                successes.append(target)
            except discord.HTTPException as e:
                await send(f"Failed to ban {target}: `{e}`")
                failures.append(str(target))
                continue

            # If the user was scheduled to be unbanned at some point,
            # delete the entry, making this a permanent ban
            try:
                g_id = str(ctx.guild.id)
                if str(target.id) in self.bot.db['bans'][g_id]['timed_bans']:
                    del self.bot.db['bans'][g_id]['timed_bans'][str(target.id)]
            except KeyError:
                pass

            # Add to modlog
            modlog_entry = hf.ModlogEntry(
                event="Ban",
                user=target,
                guild=ctx.guild,
                ctx=ctx,
                reason=hacked_reason,
                silent=silent
            )
            modlog_entry.add_to_modlog()

        # Send summary
        if successes:
            names = ", ".join(f"{u} ({u.id})" for u in successes)
            await send(f"✅ Banned as hacked: {names}")
        if failures:
            await send(f"❌ Failed to ban: {', '.join(failures)}")

    # ==================== Submod Config ====================

    submod = app_commands.Group(name="submod", description="Commands to configure server submods",
                                guild_ids=[SP_SERV_ID, CH_SERV_ID, 275146036178059265,
                                           JP_SERVER_ID])
    
    @submod.command(name="role")
    @app_commands.default_permissions()
    async def set_submod_role(self, itx: discord.Interaction, *, role: discord.Role):
        """Set the submod role for your server."""
        config = self.bot.db['submod_role'].setdefault(
            str(itx.guild.id), {'id': []})
        
        if not config['id']:
            config['id'] = []
        
        if role.id in config['id']:
            config['id'].remove(role.id)
            await itx.response.send_message(f"Removed {role.name} ({role.id}) as a submod role.")
        
        else:
            config['id'].append(role.id)
            await itx.response.send_message(f"Added {role.name} ({role.id}) as a submod role")
        
        # create and send a list of current roles
        remaining_roles = []
        for role_id in config['id']:
            potential_remaining_role = itx.guild.get_role(role_id)
            if potential_remaining_role:
                remaining_roles.append(
                    f"{potential_remaining_role.name} ({potential_remaining_role.id})")
            else:
                config['id'].remove(role_id)
        remaining_roles_str = "- " + '\n- '.join(remaining_roles)
        
        await itx.followup.send(f"Current submod roles are:\n{remaining_roles_str}")
    
    @submod.command(name="channel")
    @app_commands.default_permissions()
    async def set_submod_channel(self, itx: discord.Interaction,
                                 channel: discord.TextChannel = None):
        """Sets the channel for submods"""
        if not channel:
            channel = itx.channel
        self.bot.db['submod_channel'][str(itx.guild.id)] = channel.id
        await itx.response.send_message(
            f"Set the submod channel for this server as {channel.mention}.")
    
    @commands.group(invoke_without_command=True, aliases=['w'])
    @hf.is_trial_helper()
    async def warn(self, ctx, *, args):
        """Log a mod incident"""
        if await ciri.redirect(ctx, "warn", args):
            return
        # If log came from context command, first two characters of args will be "⁣⁣". Remove those and set ephemeral
        # variable:
        if ephemeral := args.startswith('⁣⁣'):
            args = args[2:]
        
        args = hf.args_discriminator(args)
        
        user_ids = args.user_ids
        reason = args.reason
        
        # If silent, remove -s from reason if it's there
        if silent := "-s" in reason:
            reason = re.sub(r'(?:^|\s)(-s)(?:\s|$)', ' ', reason)
            reason = re.sub(r' +', ' ', reason).strip()

        if not user_ids:
            await utils.safe_reply(ctx, "I could not find any users to warn in your command.")
            return
        
        if not reason:
            await utils.safe_send(ctx,
                                  "You must include a reason in your warning, please try again.")
            return
        
        users: List[discord.User] = []
        for user_id in user_ids:
            user = ctx.guild.get_member(user_id)  # Try finding user in guild
            if user:
                users.append(user)
            else:  # Couldn't find user in guild
                try:
                    user = await self.bot.fetch_user(user_id)
                except discord.NotFound:
                    user = None
                else:
                    if silent:
                        users.append(user)
                    else:
                        await utils.safe_send(ctx,
                                              f"The user {user} is not a member of this server so I couldn't "
                                              f"send the warning. I am aborting their warning.")
                        continue  # don't let code get to the addition of ModlogEntry object
            
            if not user:
                await utils.safe_send(ctx,
                                      f"I could not find the user {user_id}.  For warnings and mutes, "
                                      "please use either an ID or a mention to the user "
                                      "(this is to prevent mistaking people).")
        
        for user in users:
            modlog_entry = hf.ModlogEntry(event="Warning",
                                          user=user,
                                          guild=ctx.guild,
                                          ctx=ctx,
                                          silent=silent,
                                          reason=reason
                                          )
            
            emb = utils.red_embed("")
            emb.title = f"Warning from {ctx.guild.name}"
            emb.color = 0xffff00  # embed ff8800
            
            # Add reason to embed
            modlog_entry.reason = reason
            if len(reason) <= 1024:
                emb.add_field(name="Reason", value=reason, inline=False)
            elif 1024 < len(reason) <= 2048:
                emb.add_field(name="Reason", value=reason[:1024], inline=False)
                emb.add_field(name="Reason (cont.)",
                              value=reason[1024:2048], inline=False)
            else:
                await utils.safe_send(ctx,
                                      f"Your warning text is too long ({len(reason)} characters). Please write "
                                      f"a message shorter than 2048 characters.")
                return
            
            # Add default prompt to go to modbot for questions about the warning
            modbot = ctx.guild.get_member(713245294657273856)
            if not modlog_entry.silent:
                if modbot:
                    emb.add_field(name="Questions about this warning?",
                                  value=f"Please send a message to {modbot.mention}.",
                                  inline=False)
                    content = f"Questions → {modbot.mention}"
                else:
                    content = ""
            
            # Send notification to warned user if not a log
            if not modlog_entry.silent:
                try:
                    await utils.safe_send(user, content, embed=emb)
                # if bot fails to send message to user, offer to send warning to a public channel
                except discord.Forbidden:
                    await view_utils.offer_public_notification_fallback(
                        ctx, user, emb, "warning")
                except discord.HTTPException:
                    await utils.safe_send(ctx, f"I cannot send messages to {user.mention}.")
                    continue
            
            # Edit embed for internal logging view after sending initial embed to user
            emb.insert_field_at(
                0, name="User", value=f"{user.name} ({user.id})", inline=False)
            
            if silent:
                emb.title = "Log *(This incident was not sent to the user)*"
                footer_text = f"Logged by {ctx.author.name} ({ctx.author.id})"
            else:
                emb.title = "Warning"
                footer_text = f"Warned by {ctx.author.name} ({ctx.author.id})"
            
            emb.set_footer(text=footer_text)
            
            emb.add_field(name="Jump URL",
                          value=ctx.message.jump_url, inline=False)
            
            # Add to modlog
            config = modlog_entry.add_to_modlog()
            
            # Add field to confirmation showing how many incidents the user has if it's more than one
            modlog_channel = self.bot.get_channel(config['channel'])
            try:
                num_of_entries = len(config[str(user.id)])
                if num_of_entries > 1:
                    emb.add_field(
                        name="Total number of modlog entries", value=num_of_entries)
            except KeyError:
                pass
            
            edit_state = view_utils.LogEditState(
                modlog_entry=modlog_entry, base_embed=emb, current_reason=reason,
            )
            # Keep early button clicks waiting until both copies are registered.
            async with edit_state.lock:
                if modlog_channel and modlog_channel != ctx.channel:
                    summary_view = view_utils.LogEditView(
                        state=edit_state, modal_title="Edit Warning Reason",
                    )
                    summary_view.message = await utils.safe_send(
                        modlog_channel, user.id, embed=emb, view=summary_view,
                    )

                if ephemeral:  # The context-menu caller sends its own followup embed.
                    return emb

                confirmation_view = view_utils.LogEditView(
                    state=edit_state, modal_title="Edit Warning Reason",
                )
                confirmation_view.message = await utils.safe_send(
                    ctx, embed=emb, view=confirmation_view,
                )
    
    @warn.command(name="set")
    @hf.is_submod()
    async def set_warn_notification_channel(self, ctx, channel_id: Optional[str] = None):
        """
        When a warning or mute DM fails, staff can choose to send the notification
        publicly in the channel set by this command.

        Either go to the channel and type `;warn set` or specify a channel like `;warn set #channel_name` (or an ID)
        """
        config: dict = self.bot.db['modlog'].setdefault(str(ctx.guild.id), {'channel': None})
        
        if channel_id:
            if regex_result := re.search(r"^<?#?(\d{17,22})>?$", channel_id):
                channel = ctx.guild.get_channel_or_thread(int(regex_result.group(1)))
            else:
                channel = None
            
            if not view_utils.is_public_notification_channel(channel):
                await utils.safe_send(ctx,
                                      "I failed to find a usable text channel or thread. Please try again.")
                return
        else:
            channel = ctx.channel

        if not view_utils.is_public_notification_channel(channel):
            await utils.safe_send(ctx,
                                  "Please run this command in a text channel or thread.")
            return
        
        config['warn_notification_channel'] = channel.id
        await utils.safe_send(ctx,
                              f"Set the public warning/mute fallback channel to {channel.mention}.")
    
    @commands.command(aliases=["cleanup", "bclr", "bc"])
    @commands.bot_has_permissions(manage_messages=True)
    @hf.is_submod()
    async def botclear(self, ctx, num_of_messages=10):
        """Usage: `;botclear num[default:10]`

        Deletes all bot messages in the last `num` messages.

        Defaults to 10, so just `;botclear` searches last ten messages."""
        try:
            num_of_messages = int(num_of_messages)
        except ValueError:
            await utils.safe_send(ctx, "Please input an integer number of messages")
            return
        if num_of_messages > 50:
            num_of_messages = 50
            await utils.safe_send(ctx, "Setting number of messages to the maximum of `50`.",
                                  delete_after=3)
        
        await ctx.channel.purge(limit=num_of_messages,
                                check=lambda m: m.author.bot and m.content[0:7] != "Setting",
                                after=discord.utils.utcnow() - timedelta(minutes=60),
                                oldest_first=False)
        try:
            await ctx.message.add_reaction('✅')
            await asyncio.sleep(1)
            await ctx.message.delete()
        except (discord.Forbidden, discord.NotFound):
            pass
    
    # command to calculate users with most incidents in last 30 days
    @commands.command(aliases=["topwarns", "topwarn", "topwarners", "topwarning"])
    @hf.is_submod()
    async def topwarnings(self, ctx: commands.Context, days=30):
        """Shows the top 10 users with the most warnings in the last 30 days."""
        config = self.bot.db['modlog'].get(str(ctx.guild.id), {})
        if not config:
            await utils.safe_send(ctx, "This guild does not have any modlogs")
            return
        top_warnings = Counter()
        for user_id, entries in config.items():
            if not isinstance(entries, list):
                continue
            user_warnings = 0
            for entry in entries:
                # "date": "2019/07/10 03:14 UTC"
                time_str = entry['date']
                time_datetime = datetime.strptime(
                    time_str, "%Y/%m/%d %H:%M UTC").replace(tzinfo=timezone.utc)
                if (discord.utils.utcnow() - time_datetime).days < days:
                    user_warnings += 1
            if user_warnings:
                top_warnings[user_id] = user_warnings
        sorted_warnings = sorted(top_warnings.items(),
                                 key=lambda x: x[1], reverse=True)
        top_ten = sorted_warnings[:10]
        emb = discord.Embed(
            title=f"Top 10 Users with Most Logs in Last {days} Days")
        emb.description = ""
        for user_id, warnings in top_ten:
            user: Union[discord.User, discord.Member] = ctx.guild.get_member(
                int(user_id))
            if not user:
                try:
                    user = await self.bot.fetch_user(user_id)
                except discord.NotFound:
                    pass
            try:
                ban_status = await ctx.guild.fetch_ban(user)
            except (discord.NotFound, discord.Forbidden):
                ban_status = None
            if user in ctx.guild.members:
                emb.description += f"- {user.display_name} / {user.name} ({user.mention}) - {warnings} logs\n"
            elif ban_status:
                emb.description += (f"- {user.display_name} / {user.name} - "
                                    f"{warnings} logs **(banned user)**\n")
            elif user and not user in ctx.guild.members:
                emb.description += f"- {user.name} - {warnings} logs (user not in server)\n"
            else:
                emb.description += f"- {user.id} - {warnings} logs (user could not be found)\n"
        await utils.safe_send(ctx, embed=emb)


async def setup(bot):
    await bot.add_cog(Submod(bot))
