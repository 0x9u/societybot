import logging
from datetime import timedelta

from discord import (app_commands, Embed, HTTPException, Interaction, Member, Message, StageChannel, TextChannel, Thread, User,
                     VoiceChannel)
from discord.ext import commands, tasks
from discord.utils import utcnow

from database import database, Permission
from utils.categories import SERVER
from utils.embeds import BRAND_COLOR, error_embed, success_embed
from utils.permissions import has_permission
from views.portal import ConfirmView

PURGEABLE = (TextChannel, VoiceChannel, StageChannel, Thread)
AutoChannel = TextChannel | VoiceChannel
MAX_PURGE = 1000
SCAN_LIMIT = 1000  # how far back a filtered purge looks
AUTO_PURGE_MINUTES = 10
AUTO_PURGE_BATCH = 200  # per pass, a big backlog gets done over a few passes


def wanted(message: Message, user_id: int | None, contains: str | None, bots_only: bool) -> bool:
    return (not message.pinned
            and (user_id is None or message.author.id == user_id)
            and (contains is None or contains.lower() in message.content.lower())
            and (not bots_only or message.author.bot))


class Purge(commands.GroupCog, name="purge", description="bulk delete messages, by hand or automatically",
            group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.auto_purge.start()

    async def cog_unload(self):
        self.auto_purge.cancel()

    @tasks.loop(minutes=AUTO_PURGE_MINUTES)
    async def auto_purge(self):
        # one bad channel or db hiccup shouldnt end the loop for every server
        try:
            for guild_id, channel_id, hours in await database.misc.auto_purges():
                guild = self.bot.get_guild(guild_id)
                channel = guild.get_channel(channel_id) if guild else None
                if not isinstance(channel, (TextChannel, VoiceChannel)):
                    continue
                try:
                    await channel.purge(limit=AUTO_PURGE_BATCH, before=utcnow() - timedelta(hours=hours), oldest_first=True,
                                        check=lambda m: not m.pinned, reason=f"Auto purge: older than {hours}h")
                except HTTPException:
                    logging.warning(f"Couldn't auto purge {channel_id} in {guild_id}, check my permissions there")
        except Exception:
            logging.exception("Auto purge pass failed")

    @auto_purge.before_loop
    async def wait_for_ready(self):
        await self.bot.wait_until_ready()

    @staticmethod
    async def may_manage(interaction: Interaction, channel) -> bool:
        # bot's delete perm shouldnt reach channels the person couldnt clean themselves
        assert interaction.guild is not None and isinstance(interaction.user, Member)
        if not channel.permissions_for(interaction.user).manage_messages:
            await interaction.followup.send(embed=error_embed(f"you need Manage Messages in {channel.mention}"))
            return False
        bot_permissions = channel.permissions_for(interaction.guild.me)
        if not (bot_permissions.manage_messages and bot_permissions.read_message_history):
            await interaction.followup.send(embed=error_embed(
                f"i need Manage Messages and Read Message History in {channel.mention}"))
            return False
        return True

    @app_commands.command(name="messages", description="delete recent messages in this channel, pinned ones stay")
    @app_commands.describe(amount="how many messages to delete", user="only this person's messages",
                           contains="only messages with this text", bots_only="only messages from bots")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def messages(self, interaction: Interaction, amount: app_commands.Range[int, 1, MAX_PURGE],
                       user: Member | User | None = None, contains: str | None = None, bots_only: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = interaction.channel
        if not isinstance(channel, PURGEABLE):
            await interaction.followup.send(embed=error_embed("can't purge in this kind of channel"))
            return
        if not await self.may_manage(interaction, channel):
            return

        filtered = user is not None or contains is not None or bots_only
        matched = 0

        def check(message: Message) -> bool:
            nonlocal matched
            if matched >= amount or not wanted(message, user.id if user else None, contains, bots_only):
                return False
            matched += 1
            return True

        try:
            deleted = await channel.purge(limit=SCAN_LIMIT if filtered else amount, check=check,
                                          reason=f"Purged by {interaction.user} ({interaction.user.id})")
        except HTTPException:
            await interaction.followup.send(embed=error_embed("discord refused that, some messages might not be deleted"))
            return
        await interaction.followup.send(embed=success_embed(f"deleted **{len(deleted)}** messages"))

    @app_commands.command(name="auto_set", description="keep deleting messages in a channel once they get old enough")
    @app_commands.describe(channel="the channel to keep clean", older_than_hours="delete messages older than this (pinned ones stay)")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_set(self, interaction: Interaction, channel: AutoChannel, older_than_hours: app_commands.Range[int, 1, 720]):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self.may_manage(interaction, channel):
            return
        view = ConfirmView(interaction.user.id, "yes, turn it on")
        await interaction.followup.send(
            content=f"permanently delete everything in {channel.mention} older than **{older_than_hours}h**, starting now and "
                    "on repeat? pinned messages stay", view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=error_embed("cancelled, auto purge is still off"), ephemeral=True)
            return
        await database.misc.set_auto_purge(interaction.guild.id, channel.id, older_than_hours)
        await interaction.followup.send(embed=success_embed(
            f"{channel.mention} gets cleaned every {AUTO_PURGE_MINUTES} minutes now"), ephemeral=True)

    @app_commands.command(name="auto_off", description="stop auto purging a channel")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_off(self, interaction: Interaction, channel: AutoChannel):
        assert interaction.guild is not None
        await database.misc.set_auto_purge(interaction.guild.id, channel.id, None)
        await interaction.response.send_message(embed=success_embed(f"auto purge is off for {channel.mention}"), ephemeral=True)

    @app_commands.command(name="auto_list", description="show which channels get auto purged")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_list(self, interaction: Interaction):
        rows = [f"<#{c}>: older than **{h}h**" for g, c, h in await database.misc.auto_purges() if g == interaction.guild_id]
        await interaction.response.send_message(ephemeral=True, embed=Embed(
            title="Auto purge", description="\n".join(rows) or "no channels are auto purged", color=BRAND_COLOR))


async def setup(bot: commands.Bot):
    await bot.add_cog(Purge(bot))
