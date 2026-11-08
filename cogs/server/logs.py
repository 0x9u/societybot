from discord.utils import MISSING
import asyncio
import io
import logging
from typing import Literal

from discord import (app_commands, AllowedMentions, AuditLogEntry, Embed, File, ForumChannel, Guild, HTTPException, Interaction,
                     Member, Message, NotFound, RawBulkMessageDeleteEvent, RawMessageDeleteEvent, RawMessageUpdateEvent,
                     TextChannel, Thread, User, VoiceChannel, VoiceState, Webhook)
from discord.ext import commands
from discord.utils import format_dt, utcnow

from database import database, Permission
from database.server_logs import LogConfig
from utils.categories import SERVER
from utils.embeds import BRAND_COLOR, ERROR_COLOR, SUCCESS_COLOR, error_embed, success_embed
from utils.permissions import has_permission
from utils.server.logs import AUDIT_EVENTS, CATEGORIES, clip, describe_changes, describe_target

Category = Literal["messages", "members", "roles", "channels", "moderation", "voice", "server"]
Ignorable = TextChannel | VoiceChannel | ForumChannel | Thread
FIELD_LIMIT = 1024
WEBHOOK_NAME = "Server Logs"
ATTACHMENT_NAME = "deleted_messages.txt"


def message_text(message: Message) -> str:
    return clip(message.content, FIELD_LIMIT) if message.content else "*No text*"


def with_author(embed: Embed, user: Member | User) -> Embed:
    return embed.set_author(name=str(user), icon_url=user.display_avatar.url)


def attachment_lines(message: Message) -> str:
    return "\n".join(f"[{a.filename}]({a.url})" for a in message.attachments)


class Logs(commands.GroupCog, name="logs", description="Log what happens in the server to channels you pick",
           group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # guild id -> settings, every message checks them so they're only read from the db once
        self.configs: dict[int, LogConfig | None] = {}
        self.webhooks: dict[int, Webhook] = {}  # log channel id -> its webhook
        self.webhook_lock = asyncio.Lock()

    async def config(self, guild_id: int) -> LogConfig | None:
        if guild_id not in self.configs:
            self.configs[guild_id] = await database.server_logs.get_by_id(guild_id)
        return self.configs[guild_id]

    async def save(self, config: LogConfig) -> None:
        await database.server_logs.update_by_id(config.id, config, upsert=True)
        self.configs[config.id] = config

    async def send(self, guild: Guild | None, category: str, embed: Embed, *, channel_id: int | None = None,
                   user_id: int | None = None, attachment: bytes | None = None) -> None:
        if guild is None or (config := await self.config(guild.id)) is None:
            return
        log_channel_id = config.channels.get(category)
        if log_channel_id is None or user_id in config.ignored_users:
            return
        if channel_id is not None:
            source = guild.get_channel_or_thread(channel_id)
            # a thread follows its parent, and logging the log channel would only add noise
            sources = {channel_id, getattr(source, "parent_id", None)}
            if log_channel_id in sources or sources & set(config.ignored_channels):
                return
        target = guild.get_channel(log_channel_id)
        if not isinstance(target, TextChannel):
            logging.warning(f"Log channel {log_channel_id} for {category} in {guild.id} is gone")
            return
        assert self.bot.user is not None
        # twice because someone may have deleted the saved webhook, the second try makes a new one
        for _ in range(2):
            file = File(io.BytesIO(attachment), ATTACHMENT_NAME) if attachment else MISSING
            try:
                webhook = await self.webhook_for(target)
                await webhook.send(embed=embed, avatar_url=self.bot.user.display_avatar.url,
                                   allowed_mentions=AllowedMentions.none(), file=file)
                return
            except NotFound:
                self.webhooks.pop(target.id, None)
            except HTTPException:
                logging.warning(f"Couldn't post a {category} log in {guild.id}, I need Manage Webhooks in {log_channel_id}")
                return

    async def webhook_for(self, channel: TextChannel) -> Webhook:
        # locked so a burst of events can't each create their own webhook
        async with self.webhook_lock:
            if channel.id not in self.webhooks:
                assert self.bot.user is not None
                mine = [w for w in await channel.webhooks() if w.token and w.user and w.user.id == self.bot.user.id]
                self.webhooks[channel.id] = mine[0] if mine else await channel.create_webhook(name=WEBHOOK_NAME)
            return self.webhooks[channel.id]

    # --- audit log: who did what ---

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: AuditLogEntry):
        if (event := AUDIT_EVENTS.get(entry.action)) is None:
            return
        category, title, color = event
        before, after = dict(entry.before), dict(entry.after)
        details = [f"**Target:** {describe_target(entry.target, before)}"]
        if entry.user_id is not None:
            details.append(f"**By:** <@{entry.user_id}>")
        if entry.reason:
            details.append(f"**Reason:** {clip(entry.reason, 500)}")
        details += describe_changes(before, after)
        embed = Embed(title=title, description=clip("\n".join(details), 4096), color=color, timestamp=entry.created_at)
        # about a person: show them, otherwise show whoever made the change
        if person := entry.target if isinstance(entry.target, (Member, User)) else entry.user:
            with_author(embed, person)
        embed.set_footer(text=f"Target ID: {getattr(entry.target, 'id', 'unknown')}")
        await self.send(entry.guild, category, embed, user_id=entry.user_id)

    # --- messages ---

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: RawMessageUpdateEvent):
        after, before = payload.message, payload.cached_message
        # discord also sends this when a link preview loads, that isn't an edit
        if payload.guild_id is None or after.author.bot or after.edited_at is None or (before and before.content == after.content):
            return
        embed = Embed(title="✏️ Message edited", url=after.jump_url, color=BRAND_COLOR, timestamp=after.edited_at,
                      description=f"In <#{payload.channel_id}> by {after.author.mention}")
        with_author(embed, after.author)
        embed.add_field(name="Before", value=message_text(before) if before else "*Too old for me to remember*", inline=False)
        embed.add_field(name="After", value=message_text(after), inline=False)
        embed.set_footer(text=f"User ID: {after.author.id}")
        await self.send(self.bot.get_guild(payload.guild_id), "messages", embed,
                        channel_id=payload.channel_id, user_id=after.author.id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: RawMessageDeleteEvent):
        message = payload.cached_message
        if payload.guild_id is None or (message and message.author.bot):
            return
        embed = Embed(title="🗑️ Message deleted", color=ERROR_COLOR, timestamp=utcnow(),
                      description=f"In <#{payload.channel_id}>" + (f" by {message.author.mention}" if message else ""))
        if message:
            with_author(embed, message.author)
            embed.add_field(name="Message", value=message_text(message), inline=False)
            if attachments := attachment_lines(message):
                embed.add_field(name="Attachments", value=clip(attachments, FIELD_LIMIT), inline=False)
            embed.set_footer(text=f"User ID: {message.author.id} | Message ID: {message.id}")
        else:
            embed.add_field(name="Message", value="*Too old for me to remember*", inline=False)
            embed.set_footer(text=f"Message ID: {payload.message_id}")
        await self.send(self.bot.get_guild(payload.guild_id), "messages", embed, channel_id=payload.channel_id,
                        user_id=message.author.id if message else None)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: RawBulkMessageDeleteEvent):
        if payload.guild_id is None:
            return
        embed = Embed(title="🧹 Messages bulk deleted", color=ERROR_COLOR, timestamp=utcnow(),
                      description=f"**{len(payload.message_ids)}** messages in <#{payload.channel_id}>")
        remembered = sorted(payload.cached_messages, key=lambda m: m.created_at)
        lines = [f"[{m.created_at:%Y-%m-%d %H:%M}] {m.author} ({m.author.id}): {m.content}" for m in remembered]
        await self.send(self.bot.get_guild(payload.guild_id), "messages", embed, channel_id=payload.channel_id,
                        attachment="\n".join(lines).encode() if lines else None)

    # --- members and voice ---

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        embed = Embed(title="📥 Member joined", color=SUCCESS_COLOR, timestamp=utcnow(),
                      description=f"{member.mention} is member **#{member.guild.member_count}**\n"
                                  f"**Account created:** {format_dt(member.created_at, 'R')}")
        with_author(embed, member)
        embed.set_footer(text=f"User ID: {member.id}")
        await self.send(member.guild, "members", embed, user_id=member.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: Member):
        roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
        description = f"{member.mention} ({member})"
        if member.joined_at:
            description += f"\n**Joined:** {format_dt(member.joined_at, 'R')}"
        if roles:
            description += f"\n**Roles:** {clip(' '.join(roles), 3500)}"
        embed = Embed(title="📤 Member left", color=ERROR_COLOR, timestamp=utcnow(), description=description)
        with_author(embed, member)
        embed.set_footer(text=f"User ID: {member.id}")
        await self.send(member.guild, "members", embed, user_id=member.id)

    @commands.Cog.listener()
    async def on_user_update(self, before: User, after: User):
        lines = []
        if before.name != after.name:
            lines.append(f"**Username:** {before.name} → {after.name}")
        if before.global_name != after.global_name:
            lines.append(f"**Display name:** {before.global_name or '*none*'} → {after.global_name or '*none*'}")
        if before.avatar != after.avatar:
            lines.append("**Avatar changed**")
        if not lines:
            return
        for guild in after.mutual_guilds:
            embed = Embed(title="👤 Profile updated", color=BRAND_COLOR, timestamp=utcnow(),
                          description=f"{after.mention}\n" + "\n".join(lines))
            with_author(embed, after)
            if before.avatar != after.avatar:
                embed.set_thumbnail(url=after.display_avatar.url)
            embed.set_footer(text=f"User ID: {after.id}")
            await self.send(guild, "members", embed, user_id=after.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: Member, after: Member):
        if before.guild_avatar == after.guild_avatar:
            return
        embed = Embed(title="👤 Server avatar changed", color=BRAND_COLOR, timestamp=utcnow(), description=after.mention)
        with_author(embed, after)
        embed.set_thumbnail(url=after.display_avatar.url)
        embed.set_footer(text=f"User ID: {after.id}")
        await self.send(after.guild, "members", embed, user_id=after.id)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: Member, before: VoiceState, after: VoiceState):
        if before.channel == after.channel:
            return  # muting, deafening and so on
        if before.channel is None and after.channel is not None:
            title, color, text, channel = "🔊 Joined voice", SUCCESS_COLOR, after.channel.mention, after.channel
        elif after.channel is None and before.channel is not None:
            title, color, text, channel = "🔇 Left voice", ERROR_COLOR, before.channel.mention, before.channel
        else:
            title, color, text, channel = ("🔀 Switched voice", BRAND_COLOR,
                                           f"{before.channel.mention} → {after.channel.mention}", after.channel)  # type: ignore[union-attr]
        embed = Embed(title=title, color=color, timestamp=utcnow(), description=f"{member.mention} {text}")
        with_author(embed, member)
        embed.set_footer(text=f"User ID: {member.id}")
        assert channel is not None  # each branch above picked a channel that exists
        await self.send(member.guild, "voice", embed, channel_id=channel.id, user_id=member.id)

    # --- commands ---

    async def current(self, guild_id: int) -> LogConfig:
        return await self.config(guild_id) or LogConfig(_id=guild_id)

    @staticmethod
    async def can_post(interaction: Interaction, channel: TextChannel) -> bool:
        assert interaction.guild is not None
        if channel.permissions_for(interaction.guild.me).manage_webhooks:
            return True
        await interaction.response.send_message(
            embed=error_embed(f"I need Manage Webhooks in {channel.mention}, logs are posted through a webhook."), ephemeral=True)
        return False

    @app_commands.command(name="set", description="Pick the channel a category of events is logged to.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def set_(self, interaction: Interaction, category: Category, channel: TextChannel):
        assert interaction.guild is not None
        if not await self.can_post(interaction, channel):
            return
        config = await self.current(interaction.guild.id)
        config.channels[category] = channel.id
        await self.save(config)
        await interaction.response.send_message(embed=success_embed(f"Logging **{category}** to {channel.mention}."), ephemeral=True)

    @app_commands.command(name="all", description="Log every category to one channel.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def all_(self, interaction: Interaction, channel: TextChannel):
        assert interaction.guild is not None
        if not await self.can_post(interaction, channel):
            return
        config = await self.current(interaction.guild.id)
        config.channels = dict.fromkeys(CATEGORIES, channel.id)
        await self.save(config)
        await interaction.response.send_message(embed=success_embed(f"Logging everything to {channel.mention}."), ephemeral=True)

    @app_commands.command(name="off", description="Stop logging a category, or leave it empty to stop everything.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def off(self, interaction: Interaction, category: Category | None = None):
        assert interaction.guild is not None
        config = await self.current(interaction.guild.id)
        if category is None:
            config.channels = {}
        else:
            config.channels.pop(category, None)
        await self.save(config)
        await interaction.response.send_message(
            embed=success_embed(f"Stopped logging {f'**{category}**' if category else 'everything'}."), ephemeral=True)

    @app_commands.command(name="ignore", description="Stop (or start again) logging a channel or a user.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(ignored="False starts logging them again (Default: True)")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def ignore(self, interaction: Interaction, channel: Ignorable | None = None, user: Member | User | None = None,
                     ignored: bool = True):
        assert interaction.guild is not None
        if (channel is None) == (user is None):
            await interaction.response.send_message(embed=error_embed("Pick either a channel or a user."), ephemeral=True)
            return
        config = await self.current(interaction.guild.id)
        ids, target = (config.ignored_channels, channel) if channel is not None else (config.ignored_users, user)
        assert target is not None
        if ignored and target.id not in ids:
            ids.append(target.id)
        elif not ignored and target.id in ids:
            ids.remove(target.id)
        await self.save(config)
        await interaction.response.send_message(
            embed=success_embed(f"{target.mention} is {'now ignored' if ignored else 'being logged again'}."), ephemeral=True)

    @app_commands.command(name="status", description="Show what's being logged and where.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def status(self, interaction: Interaction):
        assert interaction.guild is not None
        config = await self.current(interaction.guild.id)
        lines = [f"**{c.title()}:** " + (f"<#{config.channels[c]}>" if c in config.channels else "off") for c in CATEGORIES]
        embed = Embed(title="📜 Logging", description="\n".join(lines), color=BRAND_COLOR)
        if config.ignored_channels:
            embed.add_field(name="Ignored channels", value=clip(" ".join(f"<#{i}>" for i in config.ignored_channels), FIELD_LIMIT), inline=False)
        if config.ignored_users:
            embed.add_field(name="Ignored users", value=clip(" ".join(f"<@{i}>" for i in config.ignored_users), FIELD_LIMIT), inline=False)
        if not interaction.guild.me.guild_permissions.view_audit_log:
            embed.add_field(name="⚠️ Missing permission", inline=False,
                            value="I need View Audit Log to log role, channel, server and moderation changes.")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Logs(bot))
