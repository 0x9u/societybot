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
AUTO_PURGE_BATCH = 200  # per pass, a big backlog is worked through over a few passes


def wanted(message: Message, user_id: int | None, contains: str | None, bots_only: bool) -> bool:
    return (not message.pinned
            and (user_id is None or message.author.id == user_id)
            and (contains is None or contains.lower() in message.content.lower())
            and (not bots_only or message.author.bot))


class Purge(commands.GroupCog, name="purge", description="Bulk delete messages, by hand or automatically",
            group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.auto_purge.start()

    async def cog_unload(self):
        self.auto_purge.cancel()

    @tasks.loop(minutes=AUTO_PURGE_MINUTES)
    async def auto_purge(self):
        # one bad channel or database hiccup must not end the loop for every server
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
        # the bot's permission to delete shouldn't reach channels the person couldn't clean themselves
        assert interaction.guild is not None and isinstance(interaction.user, Member)
        if not channel.permissions_for(interaction.user).manage_messages:
            await interaction.followup.send(embed=error_embed(f"You need Manage Messages in {channel.mention}."))
            return False
        bot_permissions = channel.permissions_for(interaction.guild.me)
        if not (bot_permissions.manage_messages and bot_permissions.read_message_history):
            await interaction.followup.send(embed=error_embed(
                f"I need Manage Messages and Read Message History in {channel.mention}."))
            return False
        return True

    @app_commands.command(name="messages", description="Delete recent messages in this channel, pinned ones are kept.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(amount="How many messages to delete", user="Only this person's messages",
                           contains="Only messages with this text", bots_only="Only messages from bots")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def messages(self, interaction: Interaction, amount: app_commands.Range[int, 1, MAX_PURGE],
                       user: Member | User | None = None, contains: str | None = None, bots_only: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = interaction.channel
        if not isinstance(channel, PURGEABLE):
            await interaction.followup.send(embed=error_embed("Messages can't be purged in this kind of channel."))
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
            await interaction.followup.send(embed=error_embed("Discord refused that, some messages may not have been deleted."))
            return
        await interaction.followup.send(embed=success_embed(f"Deleted **{len(deleted)}** messages."))

    @app_commands.command(name="auto_set", description="Keep deleting messages in a channel once they reach an age.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(channel="The channel to keep clean", older_than_hours="Delete messages older than this, pinned ones are kept")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_set(self, interaction: Interaction, channel: AutoChannel, older_than_hours: app_commands.Range[int, 1, 720]):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self.may_manage(interaction, channel):
            return
        view = ConfirmView(interaction.user.id, "Yes, turn it on")
        await interaction.followup.send(
            content=f"Permanently delete everything in {channel.mention} older than **{older_than_hours}h**, starting now and "
                    "continuing automatically? Pinned messages are kept.", view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=error_embed("Cancelled, auto purge wasn't turned on."), ephemeral=True)
            return
        await database.misc.set_auto_purge(interaction.guild.id, channel.id, older_than_hours)
        await interaction.followup.send(embed=success_embed(
            f"{channel.mention} will be cleaned every {AUTO_PURGE_MINUTES} minutes."), ephemeral=True)

    @app_commands.command(name="auto_off", description="Stop auto purging a channel.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_off(self, interaction: Interaction, channel: AutoChannel):
        assert interaction.guild is not None
        await database.misc.set_auto_purge(interaction.guild.id, channel.id, None)
        await interaction.response.send_message(embed=success_embed(f"Auto purge is off for {channel.mention}."), ephemeral=True)

    @app_commands.command(name="auto_list", description="Show which channels are auto purged.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def auto_list(self, interaction: Interaction):
        rows = [f"<#{c}>: older than **{h}h**" for g, c, h in await database.misc.auto_purges() if g == interaction.guild_id]
        await interaction.response.send_message(ephemeral=True, embed=Embed(
            title="🧹 Auto purge", description="\n".join(rows) or "No channels are auto purged.", color=BRAND_COLOR))


async def setup(bot: commands.Bot):
    await bot.add_cog(Purge(bot))
