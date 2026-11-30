import io
import re
from datetime import timedelta

import discord

from . import helper_functions as hf
from .BotUtils import bot_utils as utils


CIRI_ID = 299335689558949888
SILENT_WARNING_FLAG = re.compile(r"(?<!\S)(?:-s|--silent)(?!\S)")


def record_audit_action(entry: discord.AuditLogEntry, event: str, reason: str | None, length: str | None = None):
    config = hf.add_to_modlog(None, [entry.target, entry.guild], event, reason, False, length, entry.created_at)
    if config is not None:
        config[str(entry.target.id)][-1]["author_id"] = entry.user_id


async def redirect(ctx, command: str, args: str) -> bool:
    """Send staff the equivalent Ciri command in the Japanese server."""
    if getattr(ctx.guild, "id", None) != hf.JP_SERVER_ID:
        return False
    actor = ctx.interaction.user if ctx.interaction else ctx.author
    if actor == ctx.guild.me:
        return False
    if command in {"log", "warn"} and getattr(ctx.command, "qualified_name", None) == "unban":
        # Keep the automatic modlog entry created after an unban.
        return False

    instruction = f"Please use Ciri's `,{command}` command in this server."
    if command in {"ban", "mute", "vm"}:
        parsed = hf.args_discriminator(args)
        if parsed.user_ids:
            parts = [str(user_id) for user_id in parsed.user_ids]
            reason = parsed.reason.strip()
            if command == "mute":
                if parsed.length:
                    days, hours, minutes, seconds = parsed.length
                    duration = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
                    parts.append(hf.format_interval(duration, show_seconds=True, include_spaces=False))
                else:
                    parts.append("1d")
                if re.search(r"(?<!\S)-[sn](?!\S)", reason):
                    reason = re.sub(r"(?<!\S)-[sn](?!\S)", "", reason).strip()
                    instruction += " Ciri's mute command has no documented silent option."
            elif command == "ban":
                # Rai's confirmation defaults to keeping messages. Ciri defaults to deleting one day.
                if not re.search(r"(?<!\S)(?:-d|--days)(?!\S)", reason):
                    parts.append("-d 0")
                if parsed.time_arg:
                    instruction += " Ciri's ban command is permanent. Use the command below only for a permanent ban."
            elif parsed.time_arg:
                instruction += " Ciri's voice mute command takes no duration. Use the command below only without a timer."
            if reason:
                parts.append(reason)
            args = " ".join(parts)

    content = f",{command} {args.strip()}".rstrip()
    options = {"ephemeral": True} if ctx.interaction else {}
    await utils.safe_send(ctx, instruction, **options)
    if len(content) > 1992 or "```" in content:
        await utils.safe_send(ctx, file=discord.File(io.BytesIO(content.encode()), filename="ciri-command.txt"), **options)
    else:
        await utils.safe_send(ctx, f"```\n{content}\n```", **options)
    return True
