from discord.ext import commands
from discord import app_commands, Interaction, TextChannel, Embed, Color, Attachment, NotFound
from discord.abc import Messageable

from database import database, RubricConfig
from utils.embeds import success_embed, error_embed

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import logging

from database import database, RubricConfig, Permission
from utils.embeds import success_embed, error_embed

from utils.rubric import fetch_membership_count

from utils.permissions import has_permission

class Rubric(commands.GroupCog, name="rubric", description="Rubric commands"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    @commands.Cog.listener()
    async def on_ready(self):
        logging.info("Rubric cog loaded")

        logging.info("Loading tasks")
        rubrics = await database.rubrics.get_all()

        for rubric in rubrics:
            logging.info(f"Loading task for {rubric.id}")
            if rubric.channel_id != 0 and rubric.message_id != 0:
                # on_ready fires again on reconnect, so replace existing jobs
                self.scheduler.add_job(self.__update_membership_message, CronTrigger.from_crontab(
                    rubric.cron_time), args=[rubric], id=str(rubric.id), replace_existing=True)

        if not self.scheduler.running:
            self.scheduler.start()

    @app_commands.command(name="setup", description="Setup rubric credentials",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(session_id="Your rubric session id.", society_id="Your rubric society id.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def setup(self, interaction: Interaction, session_id: str, society_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if not society_id.isdigit():
            await interaction.followup.send(embed=error_embed("Society id must be a number."))
            return

        if await database.rubrics.get_by_id(interaction.guild.id):
            await database.rubrics.delete_by_id(interaction.guild.id)

        guild_id = interaction.guild.id

        await database.rubrics.update_by_id(guild_id,
                RubricConfig(_id=guild_id, session_id=session_id, society_id=society_id), upsert=True)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric."))

    @app_commands.command(name="setup_membership", description="Setup rubric membership display",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(title="The title of the rubric.",
                           content="The content of the rubric.",
                           color="The colour of the rubric (hex).")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def setup_membership(self, interaction: Interaction, title: str, content: str, color: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        rubric.title = title
        format_index = content.find("%d")
        if format_index == -1:
            content += " %d"

        rubric.content = content

        # todo: make this a converter
        try:
            rubric.color = Color.from_str(color).value
        except ValueError:
            await interaction.followup.send(embed=error_embed("Please input a valid colour."))
            return

        await database.rubrics.update_by_id(interaction.guild.id, rubric)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric membership."))

    @app_commands.command(name="schedule_membership", 
                          description="Schedule a cron job to display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @app_commands.describe(channel="The channel to display rubric membership to.",
                           cron_time="The cron time to display rubric membership.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def schedule_membership(self, interaction: Interaction, channel: TextChannel, cron_time: str = "0 12 * * *"):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        try:
            trigger = CronTrigger.from_crontab(cron_time)
        except ValueError:
            await interaction.followup.send(embed=error_embed(f"Invalid cron time: `{cron_time}`"))
            return

        rubric.channel_id = channel.id
        rubric.cron_time = cron_time

        msg = await channel.send(embed=await Rubric.__create_membership_embed(rubric))
        rubric.message_id = msg.id
        await database.rubrics.update_by_id(rubric.id, rubric)

        if self.scheduler.get_job(str(rubric.id)):
            self.scheduler.remove_job(str(rubric.id))

        self.scheduler.add_job(self.__update_membership_message, trigger, args=[rubric], id=str(rubric.id))
        await interaction.followup.send(embed=success_embed("Rubric membership display updated."))
    
    @app_commands.command(name="update_membership", description="Force update the displayed rubric membership.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def update_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        await self.__update_membership_message(rubric)
        await interaction.followup.send(embed=success_embed("Rubric membership updated"))

    @app_commands.command(name="display_membership", description="Display rubric membership to a channel.",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def display_membership(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first."))
            return

        if not isinstance(interaction.channel, Messageable):
            await interaction.followup.send(embed=error_embed("Can't send messages in this channel."))
            return

        await interaction.channel.send(embed=await Rubric.__create_membership_embed(rubric))

    async def __update_membership_message(self, rubric_info: RubricConfig):
        # scheduled jobs hold the config from when they were made, refetch for latest content
        rubric_info = await database.rubrics.get_by_id(rubric_info.id) or rubric_info

        try:
            guild = await self.bot.fetch_guild(rubric_info.id)
            channel = await guild.fetch_channel(rubric_info.channel_id)
            if not isinstance(channel, Messageable):
                logging.error("Channel can't be messaged", stack_info=True)
                return
            message = await channel.fetch_message(rubric_info.message_id)
        except NotFound:
            logging.error("Guild, channel or message not found", stack_info=True)
            return


        logging.info("Updating rubric message")

        await message.edit(embed=await Rubric.__create_membership_embed(rubric_info))
        
    @staticmethod
    async def __create_membership_embed(rubric_info: RubricConfig):
        return Embed(
            title=rubric_info.title,
            description=rubric_info.content.replace("%d",
                await fetch_membership_count(rubric_info.session_id, rubric_info.society_id)
            ),
            color=rubric_info.color  # ceebs making colors an option
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(Rubric(bot))
