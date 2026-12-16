import asyncio
import logging

import discord

from . import helper_functions as hf
from .BotUtils import bot_utils as utils
from .role_members import recent_role_counts

JP_GUILD_ID = 189571157446492161
ACTIVE_STAFF_ROLE_ID = 240647591770062848
STAFF_REVIEW_ROLE_ID = 755269385094168576
STAFF_ALERT_CHANNEL_ID = 755269708579733626
DEFAULT_BAN_REASON = "Banned following an Active Staff report."
REVIEW_TIMEOUT = 24 * 60 * 60
RESOLVED_STAFF_PING_TITLE = "~~Staff Ping~~ RESOLVED ✅"

logger = logging.getLogger(__name__)


def is_active_staff_ping(message: discord.Message) -> bool:
    return (
        message.guild is not None
        and message.guild.id == JP_GUILD_ID
        and any(role.id == ACTIVE_STAFF_ROLE_ID for role in message.role_mentions)
    )


async def reported_message(ping: discord.Message) -> discord.Message | None:
    reference = ping.reference
    if (ping.type != discord.MessageType.reply or not reference or not reference.message_id
            or reference.channel_id != ping.channel.id):
        return None

    if isinstance(reference.resolved, discord.DeletedReferencedMessage):
        return None
    if message := reference.resolved or reference.cached_message:
        return message
    try:
        return await ping.channel.fetch_message(reference.message_id)
    except discord.HTTPException:
        return None


async def resolve_staff_ping(message: discord.Message, moderator: discord.Member) -> None:
    embed = message.embeds[0].copy()
    if embed.title == RESOLVED_STAFF_PING_TITLE:
        return
    embed.colour = 0x77B255
    embed.title = RESOLVED_STAFF_PING_TITLE
    embed.set_footer(text=f"Resolved by {moderator}")
    await message.edit(view=None, embed=embed)
    try:
        await message.add_reaction("✅")
    except discord.HTTPException:
        pass  # The embed has already been resolved.


class ActiveStaffReview(utils.RaiView):
    def __init__(self, bot, ping: discord.Message, original: discord.Message,
                 staff_alert: discord.Message | None):
        super().__init__(timeout=REVIEW_TIMEOUT)
        self.bot = bot
        self.ping = ping
        self.target = original.author
        self.staff_alert = staff_alert
        self.message: discord.Message | None = None
        self.action = asyncio.Lock()
        self.resolved = False

        self.embed = discord.Embed(
            title="Active Staff Review",
            description=f"**Reported member** · {self.target.mention}\n[View reported message]({original.jump_url})",
            color=0x5865F2,
            timestamp=ping.created_at,
        )
        self.embed.set_thumbnail(url=self.target.display_avatar.url)
        self.embed.set_footer(text=f"User ID · {self.target.id}")
        joined_at = getattr(self.target, 'joined_at', None)
        self.embed.add_field(
            name="Joined server", value=discord.utils.format_dt(joined_at, 'R') if joined_at else "Unknown",
        )
        self.embed.add_field(name="Account created", value=discord.utils.format_dt(self.target.created_at, 'R'))
        stats = bot.stats.get(str(ping.guild.id), {})
        counts = recent_role_counts([self.target], stats)
        activity = f"{counts[self.target.id]:,}" if counts is not None else "Unavailable"
        self.embed.add_field(name="Messages · 30 days", value=activity)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (not interaction.guild or interaction.guild.id != JP_GUILD_ID
                or not any(role.id == STAFF_REVIEW_ROLE_ID for role in getattr(interaction.user, 'roles', ()))):
            await interaction.response.send_message("Only authorized staff can review this report.", ephemeral=True)
            return False
        if self.action.locked() or self.is_finished():
            await interaction.response.send_message("This report is already being handled or closed.", ephemeral=True)
            return False
        return True

    async def update_card(self, status: str, colour: int) -> bool:
        embed = self.embed.copy()
        embed.colour = colour
        embed.add_field(name="Outcome", value=status, inline=False)
        try:
            await self.message.edit(embed=embed, view=None, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.warning("Could not update Active Staff review for ping %s", self.ping.id, exc_info=True)
            return False
        return True

    async def on_timeout(self) -> None:
        async with self.action:
            if not self.resolved and self.message:
                await self.update_card("Review expired", 0x747F8D)

    @discord.ui.button(label="Ban User", style=discord.ButtonStyle.danger)
    async def ban_user(self, interaction: discord.Interaction, _: discord.ui.Button):
        await interaction.response.send_modal(ActiveStaffBanReason(self))

    @discord.ui.button(label="False Alarm", style=discord.ButtonStyle.secondary)
    async def false_alarm(self, interaction: discord.Interaction, _: discord.ui.Button):
        async with self.action:
            await interaction.response.defer(ephemeral=True, thinking=True)
            self.resolved = await self.update_card(f"Marked as false alarm by {interaction.user.mention}", 0x747F8D)
            if self.resolved:
                self.stop()
            await interaction.edit_original_response(content=(
                "Marked as false alarm." if self.resolved else "I couldn't update this report."
            ))

    async def submit_ban(self, interaction: discord.Interaction, reason: str) -> None:
        if not await self.interaction_check(interaction):
            return
        if not reason:
            await interaction.response.send_message("Enter a reason for the ban.", ephemeral=True)
            return

        async with self.action:
            await interaction.response.defer(ephemeral=True, thinking=True)
            guild, moderator = interaction.guild, interaction.user
            bot_member = guild.me
            if not bot_member or not bot_member.guild_permissions.ban_members:
                await interaction.edit_original_response(content="I need the Ban Members permission to do this.")
                return
            try:
                member = guild.get_member(self.target.id)
                if member is None:
                    try:
                        member = await guild.fetch_member(self.target.id)
                    except discord.NotFound:
                        pass  # A reported user who left can still be banned by ID.
                protected_user = self.target.id in (guild.owner_id, moderator.id, bot_member.id)
                above_bot = member and member.top_role >= bot_member.top_role
                above_moderator = member and moderator.id != guild.owner_id and member.top_role >= moderator.top_role
                if protected_user or above_bot or above_moderator:
                    await interaction.edit_original_response(content="You or Rai cannot ban this member due to role hierarchy.")
                    return
                ctx = await self.bot.get_context(self.ping)
                ctx.author = moderator
                audit_reason = f"*by* {moderator.mention} ({moderator.name})\n**Reason:** {reason}"
                await guild.ban(member or self.target, reason=audit_reason,
                                delete_message_seconds=24 * 60 * 60)
            except discord.HTTPException:
                logger.warning("Could not ban member %s for Active Staff ping %s", self.target.id, self.ping.id, exc_info=True)
                await interaction.edit_original_response(content="Discord couldn't complete the ban. The report is still open.")
                return

            self.resolved = True
            self.stop()
            self.bot.db.get('bans', {}).get(str(guild.id), {}).get('timed_bans', {}).pop(str(self.target.id), None)
            hf.ModlogEntry(event="Ban", user=self.target, guild=guild, ctx=ctx, reason=reason, silent=True).add_to_modlog()

            card_updated = await self.update_card(f"Banned by {moderator.mention}", 0xED4245)
            result = f"Banned {self.target.mention}."
            if not card_updated:
                result += " I couldn't update this review card."
            if not await self.resolve_alert(moderator):
                result += " I couldn't mark the staff alert as resolved."
            await interaction.edit_original_response(content=result, allowed_mentions=discord.AllowedMentions.none())

    async def resolve_alert(self, moderator: discord.Member) -> bool:
        alert = self.staff_alert
        if not alert:
            return False
        try:
            alert = await alert.channel.fetch_message(alert.id)
        except discord.NotFound:
            return False
        except discord.HTTPException:
            # Rai can edit its own alert even if it cannot read channel history.
            pass
        try:
            if alert.embeds:
                await resolve_staff_ping(alert, moderator)
                return True
        except discord.HTTPException:
            logger.warning("Could not resolve staff alert %s", alert.id, exc_info=True)
        return False


class ActiveStaffBanReason(utils.RaiModal, title="Ban User"):
    def __init__(self, review: ActiveStaffReview):
        super().__init__(timeout=5 * 60)
        self.review = review
        self.reason = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=True, default=DEFAULT_BAN_REASON, max_length=400,
        )
        self.add_item(discord.ui.Label(
            text="Ban reason", description="Deletes the user's messages from the last 24 hours.",
            component=self.reason,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.review.submit_ban(interaction, self.reason.value.strip())
