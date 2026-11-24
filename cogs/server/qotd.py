from discord.ext import commands
from utils.categories import SERVER
from discord import (app_commands, Interaction, Message, RawReactionActionEvent, RawReactionClearEvent,
                     RawReactionClearEmojiEvent, RawMessageDeleteEvent, TextChannel, ForumChannel, VoiceChannel,
                     Forbidden, HTTPException, NotFound)
from discord.abc import Messageable

import logging
import re

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from database import database, Permission
from database.qotd import QotdConfig
from utils.embeds import error_embed, success_embed
from utils.permissions import has_permission
from utils.server.qotd import TZ, DEFAULT_TIME, parse_time, sent_on, beats, top_reaction_count, quote_embed, now

MESSAGE_LINK = re.compile(r"discord(?:app)?\.com/channels/\d+/(\d+)/(\d+)")


def allowed(config: QotdConfig, channel) -> bool:
    # thread counts as its parent channel
    return channel.id in config.allowlist or getattr(channel, "parent_id", None) in config.allowlist


class Qotd(commands.GroupCog, name="qotd", description="quote of the day: the most reacted message, posted daily",
           group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()
        self.loaded = False
        # guild id to last auto posted message, so more reactions on it dont queue it again
        # shortcut: lost on restart, store it on QotdConfig if repeats after a restart matter
        self.posted: dict[int, int] = {}

    async def cog_load(self):
        self.scheduler.start()

    @commands.Cog.listener()
    async def on_ready(self):
        # on_ready repeats after reconnects, jobs only need adding once
        if self.loaded:
            return
        for config in await database.qotd.get_all():
            self.schedule(config)
        self.loaded = True

    async def cog_unload(self):
        self.scheduler.shutdown(wait=False)

    def schedule(self, config: QotdConfig):
        hour, minute = parse_time(config.time) or parse_time(DEFAULT_TIME)  # type: ignore[misc]
        self.scheduler.add_job(self.post_scheduled, CronTrigger(hour=hour, minute=minute, timezone=TZ),
                               args=[config.id], id=str(config.id), replace_existing=True,
                               misfire_grace_time=3600, coalesce=True)

    # tracking today's most reacted message

    async def fetch(self, channel_id: int, message_id: int) -> Message | None:
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, Messageable):
            return None
        try:
            return await channel.fetch_message(message_id)
        except (NotFound, Forbidden, HTTPException):
            return None

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: RawReactionActionEvent):
        # only today's messages count, date is in the id so older ones cost nothing
        if payload.guild_id is None or sent_on(payload.message_id) != now().date():
            return
        config = await database.qotd.get_by_id(payload.guild_id)
        if config is None or not config.allowlist or payload.message_id == self.posted.get(payload.guild_id):
            return
        # check before fetching, a reaction anywhere else shouldnt cost a discord request
        channel = self.bot.get_channel(payload.channel_id)
        if channel is None or not allowed(config, channel):
            return
        message = await self.fetch(payload.channel_id, payload.message_id)
        if message is None or message.author.bot or not (message.content or message.attachments):
            return
        target = self.bot.get_channel(config.channel_id)
        if message.channel.is_nsfw() and not (isinstance(target, TextChannel) and target.is_nsfw()):  # type: ignore[union-attr]
            return
        count = top_reaction_count(message)
        if beats(config.candidate, count, now().date()):
            await database.qotd.set_candidate(payload.guild_id, {
                "channel_id": message.channel.id, "message_id": message.id,
                "reaction_count": count, "day": now().date().isoformat()})

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: RawReactionActionEvent):
        if payload.guild_id is None or sent_on(payload.message_id) != now().date():
            return
        await self.recount(payload.guild_id, payload.channel_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_reaction_clear(self, payload: RawReactionClearEvent):
        if payload.guild_id is not None:
            await database.qotd.clear_candidate_if(payload.guild_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_reaction_clear_emoji(self, payload: RawReactionClearEmojiEvent):
        if payload.guild_id is not None:
            await self.recount(payload.guild_id, payload.channel_id, payload.message_id)

    async def recount(self, guild_id: int, channel_id: int, message_id: int):
        config = await database.qotd.get_by_id(guild_id)
        if config is None or not config.candidate or config.candidate["message_id"] != message_id:
            return
        message = await self.fetch(channel_id, message_id)
        count = top_reaction_count(message) if message else 0
        if count == 0:
            await database.qotd.clear_candidate_if(guild_id, message_id)
        else:
            await database.qotd.set_fields(guild_id, {"candidate.reaction_count": count})

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: RawMessageDeleteEvent):
        if payload.guild_id is not None:
            await database.qotd.clear_candidate_if(payload.guild_id, payload.message_id)

    # posting

    async def post(self, config: QotdConfig, message: Message) -> str | None:
        # returns an error, or None once posted
        channel = self.bot.get_channel(config.channel_id)
        if not isinstance(channel, TextChannel):
            return "the quote channel is gone, run `/qotd setup` again"
        try:
            posted = await channel.send(embed=quote_embed(message))
        except (Forbidden, HTTPException) as e:
            return f"couldn't post the quote: {e}"
        if config.threads:
            try:
                await posted.create_thread(name="Discussion")
            except (Forbidden, HTTPException):
                logging.warning(f"Couldn't open a quote thread in {channel.id}")
        return None

    async def post_scheduled(self, guild_id: int) -> str | None:
        config = await database.qotd.get_by_id(guild_id)
        candidate = await database.qotd.take_candidate(guild_id)
        if config is None or candidate is None:
            return None  # nothing got reactions today
        message = await self.fetch(candidate["channel_id"], candidate["message_id"])
        if message is None:
            error = "the picked message got deleted"
        elif not allowed(config, message.channel):
            error = "the picked message's channel isn't allowed anymore"
        else:
            error = await self.post(config, message)
            if error:
                await database.qotd.set_fields(guild_id, {"candidate": candidate})  # keep it so it can be retried
            else:
                self.posted[guild_id] = message.id
        if error:
            logging.warning(f"Quote of the day in {guild_id}: {error}")
        return error

    # commands

    @app_commands.command(name="setup", description="pick where and when the quote of the day gets posted")
    @app_commands.describe(time="24 hour time in Sydney, e.g. 21:00 (default: current time, or 21:00)")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def setup(self, interaction: Interaction, channel: TextChannel, time: str | None = None):
        assert interaction.guild is not None
        existing = await database.qotd.get_by_id(interaction.guild.id)
        time = time or (existing.time if existing else DEFAULT_TIME)  # moving the channel keeps the time
        if parse_time(time) is None:
            await interaction.response.send_message(embed=error_embed("use 24 hour time like `21:00`"), ephemeral=True)
            return
        if not channel.permissions_for(interaction.guild.me).send_messages:
            await interaction.response.send_message(embed=error_embed(f"i can't post in {channel.mention}"), ephemeral=True)
            return
        config = (existing or QotdConfig(_id=interaction.guild.id, channel_id=channel.id)).model_copy(
            update={"channel_id": channel.id, "time": time})
        await database.qotd.update_by_id(interaction.guild.id, config, upsert=True)
        self.schedule(config)
        await interaction.response.send_message(embed=success_embed(
            f"quote of the day goes in {channel.mention} at {time} (Sydney time)\n"
            "use `/qotd allow` to pick which channels it can quote from"))

    async def config_or_error(self, interaction: Interaction) -> QotdConfig | None:
        config = await database.qotd.get_by_id(interaction.guild_id or 0)
        if config is None:
            await interaction.response.send_message(embed=error_embed("run `/qotd setup` first"), ephemeral=True)
        return config

    @app_commands.command(name="threads", description="open a discussion thread on each quote")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def threads(self, interaction: Interaction, enabled: bool):
        if await self.config_or_error(interaction) is None:
            return
        await database.qotd.set_fields(interaction.guild_id, {"threads": enabled})  # type: ignore[arg-type]
        await interaction.response.send_message(embed=success_embed(f"discussion threads {'on' if enabled else 'off'}"))

    @app_commands.command(name="allow", description="pick which channels messages can be quoted from")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def allow(self, interaction: Interaction, channel: TextChannel | ForumChannel | VoiceChannel, enabled: bool = True):
        if await self.config_or_error(interaction) is None:
            return
        changed = await database.qotd.toggle_allowlist(interaction.guild_id, channel.id, enabled)  # type: ignore[arg-type]
        state = "can be picked" if enabled else "won't be picked"
        await interaction.response.send_message(embed=success_embed(
            f"messages in {channel.mention} {state}" if changed else f"messages in {channel.mention} already {state}"))

    @app_commands.command(name="quote", description="post any message as a quote rn")
    @app_commands.describe(message="a message link, or the id of a message in this channel")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def quote(self, interaction: Interaction, message: str):
        if (config := await self.config_or_error(interaction)) is None:
            return
        await interaction.response.defer(ephemeral=True)
        link = MESSAGE_LINK.search(message)
        channel_id, message_id = (int(link.group(1)), int(link.group(2))) if link else \
            (interaction.channel_id, int(message) if message.strip().isdigit() else 0)
        found = await self.fetch(channel_id or 0, message_id) if message_id else None
        # bot can read channels the person quoting cant
        if (found is None or found.guild != interaction.guild
                or not found.channel.permissions_for(interaction.user).read_message_history):  # type: ignore[union-attr,arg-type]
            await interaction.followup.send(embed=error_embed("couldn't find that message"))
            return
        error = await self.post(config, found)
        await interaction.followup.send(embed=error_embed(error) if error else success_embed("quoted"))

    @app_commands.command(name="post_now", description="post today's top message now instead of waiting")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def post_now(self, interaction: Interaction):
        if (config := await self.config_or_error(interaction)) is None:
            return
        await interaction.response.defer(ephemeral=True)
        if not config.candidate:
            await interaction.followup.send(embed=error_embed("nothing has reactions yet today"))
            return
        error = await self.post_scheduled(interaction.guild_id)  # type: ignore[arg-type]
        await interaction.followup.send(embed=error_embed(error) if error else success_embed("posted today's quote"))

    @app_commands.command(name="next", description="preview what'll get posted (only you see it)")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def next_(self, interaction: Interaction):
        if (config := await self.config_or_error(interaction)) is None:
            return
        await interaction.response.defer(ephemeral=True)
        candidate = config.candidate
        message = await self.fetch(candidate["channel_id"], candidate["message_id"]) if candidate else None
        if message is None:
            await interaction.followup.send(embed=error_embed("nothing has reactions yet today"))
            return
        await interaction.followup.send(content=f"posting at {config.time} (Sydney time):", embed=quote_embed(message))


async def setup(bot: commands.Bot):
    await bot.add_cog(Qotd(bot))
