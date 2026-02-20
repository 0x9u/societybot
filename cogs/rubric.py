from discord.ext import commands
from discord import app_commands, Interaction, TextChannel, Embed, Color

from database import database, RubricConfig
from utils.embeds import success_embed, error_embed

import aiohttp

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import logging
import json

API_BASE = "https://api.hellorubric.com/"
MEMBERSHIPS_ENDPOINT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"


class Rubric(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    rubric_group = app_commands.Group(
        name="rubric", description="Rubric commands")

    @commands.Cog.listener()
    async def on_ready(self):
        logging.info("Rubric cog loaded")

        logging.info("Loading tasks")
        rubrics = await database.rubrics.get_all()

        for rubric in rubrics:
            logging.info(f"Loading task for {rubric.id}")
            if rubric.channel_id != 0 and rubric.message_id != 0:
                self.scheduler.add_job(self._update_message, CronTrigger.from_crontab(
                    rubric.cron_time), args=[rubric], id=str(rubric.id))

        self.scheduler.start()

    @rubric_group.command(name="setup", description="Setup rubric credentials")
    @app_commands.describe(session_id="Your rubric session id", rubric_email="Your rubric email")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def setup(self, interaction: Interaction, session_id: str, rubric_email: str):
        await interaction.response.defer(ephemeral=True)

        if await database.rubrics.get_by_id(interaction.guild.id):
            await database.rubrics.delete_by_id(interaction.guild.id)

        guild_id = interaction.guild.id

        await database.rubrics.update_by_id(guild_id, RubricConfig(id=guild_id, session_id=session_id, email=rubric_email), upsert=True)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric"))

    @rubric_group.command(name="setup_membership", description="Setup rubric membership display")
    @app_commands.describe(title="The title of the rubric", content="The content of the rubric", color="The colour of the rubric (hex)")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def setup_membership(self, interaction: Interaction, title: str, content: str, color: str):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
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
            await interaction.followup.send(embed=error_embed("Please input a valid colour"))
            return

        await database.rubrics.update_by_id(interaction.guild.id, rubric)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric membership"))

    @rubric_group.command(name="schedule_membership", 
                          description="Schedule a cron job to display rubric membership to a channel")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def schedule_membership(self, interaction: Interaction, channel: TextChannel, cron_time: str = "* 12 * * *"):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first"))
            return

        rubric.channel_id = channel.id
        rubric.cron_time = cron_time

        msg = await channel.send(embed=await self._create_embed(rubric))
        rubric.message_id = msg.id
        await database.rubrics.update_by_id(rubric.id, rubric)

        if self.scheduler.get_job(str(rubric.id)):
            self.scheduler.remove_job(str(rubric.id))

        self.scheduler.add_job(self._update_message, CronTrigger.from_crontab(
            cron_time), args=[rubric], id=str(rubric.id))
        await interaction.followup.send(embed=success_embed("Rubric membership display updated"))
    
    @rubric_group.command(name="update_membership", description="Force update the displayed rubric membership")
    async def update_membership(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first"))
            return

        await self._update_message(rubric)
        await interaction.followup.send(embed=success_embed("Rubric membership updated"))

    @rubric_group.command(name="display_membership", description="Display rubric membership to a channel")
    async def display_membership(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first"))
            return

        await interaction.channel.send(embed=await self._create_embed(rubric))

    async def _update_message(self, rubric_info: RubricConfig):
        guild = await self.bot.fetch_guild(rubric_info.id)
        if guild is None:
            logging.error("Guild not found", stack_info=True)
            return

        channel = await guild.fetch_channel(rubric_info.channel_id)
        if channel is None:
            logging.error("Channel not found", stack_info=True)
            return

        message = await channel.fetch_message(rubric_info.message_id)
        if message is None:
            logging.error("Message not found", stack_info=True)
            return

        logging.info("Updating rubric message")

        await message.edit(embed=await self._create_embed(rubric_info))

    async def _create_embed(self, rubric_info: RubricConfig):
        return Embed(
            title=rubric_info.title,
            description=rubric_info.content.replace("%d", await self._fetch_membership_count(rubric_info.session_id, rubric_info.email)),
            color=rubric_info.color  # ceebs making colors an option
        )

    async def _fetch_membership_count(self, session_id: str, email: str) -> str:
        """
        
        """
        async with aiohttp.ClientSession() as session:
            logging.info("Fetching membership count")

            details = {
                "sessionid": session_id,
                "email": email  # email not necessary but will cause 12 second query if omitted
            }

            req_data = {
                "details": json.dumps(details),
                "endpoint": MEMBERSHIPS_ENDPOINT
            }

            async with session.post(API_BASE, data=req_data,
                                    headers={"Content-Type": "application/x-www-form-urlencoded"}) as resp:
                if resp.status == 200:
                    data = await resp.json()

                    if not data["success"]:
                        return None
                    
                    logging.debug(f"fetched membership count: {data=}")
                    active_members: str = data["activemembers"]
                    return active_members
                else:
                    raise Exception(
                        f"Error fetching membership count: {resp.status}")


async def setup(bot: commands.Bot):
    await bot.add_cog(Rubric(bot))
