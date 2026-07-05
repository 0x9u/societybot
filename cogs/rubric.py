from discord.ext import commands
from discord import app_commands, Interaction, TextChannel, Embed, Color, Attachment

from database import database, RubricConfig
from utils.embeds import success_embed, error_embed

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from utils.rubric import fetch_membership_count, fetch_events, fetch_recurring_event_details
from utils.google import copy_shared_file_to_drive, delete_file_from_drive

from googleapiclient.errors import HttpError as GoogleHttpError

from views import PaginationView, PageIterator, Page

from modals.rubric import SubmissionModalPart1

from typing import Optional

import logging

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
                self.scheduler.add_job(self.__update_membership_message, CronTrigger.from_crontab(
                    rubric.cron_time), args=[rubric], id=str(rubric.id))

        self.scheduler.start()

    @app_commands.command(name="setup", description="Setup rubric credentials")
    @app_commands.describe(session_id="Your rubric session id", rubric_email="Your rubric email")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def setup(self, interaction: Interaction, session_id: str, rubric_email: str):
        await interaction.response.defer(ephemeral=True)

        if await database.rubrics.get_by_id(interaction.guild.id):
            await database.rubrics.delete_by_id(interaction.guild.id)

        guild_id = interaction.guild.id

        await database.rubrics.update_by_id(guild_id, RubricConfig(id=guild_id, session_id=session_id, email=rubric_email), upsert=True)

        await interaction.followup.send(embed=success_embed("Setup completed for rubric"))

    @app_commands.command(name="setup_membership", description="Setup rubric membership display")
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

    @app_commands.command(name="schedule_membership", 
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

        msg = await channel.send(embed=await Rubric.__create_membership_embed(rubric))
        rubric.message_id = msg.id
        await database.rubrics.update_by_id(rubric.id, rubric)

        if self.scheduler.get_job(str(rubric.id)):
            self.scheduler.remove_job(str(rubric.id))

        self.scheduler.add_job(self.__update_membership_message, CronTrigger.from_crontab(
            cron_time), args=[rubric], id=str(rubric.id))
        await interaction.followup.send(embed=success_embed("Rubric membership display updated"))
    
    @app_commands.command(name="update_membership", description="Force update the displayed rubric membership")
    async def update_membership(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first"))
            return

        await self.__update_membership_message(rubric)
        await interaction.followup.send(embed=success_embed("Rubric membership updated"))

    @app_commands.command(name="display_membership", description="Display rubric membership to a channel")
    async def display_membership(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if not rubric.content:
            await interaction.followup.send(embed=error_embed("Please setup rubric membership first"))
            return

        await interaction.channel.send(embed=await Rubric.__create_membership_embed(rubric))

    async def __update_membership_message(self, rubric_info: RubricConfig):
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

        await message.edit(embed=await Rubric.__create_membership_embed(rubric_info))
    
    # default google form to use
    @app_commands.command(name="list_events", description="List events or list events created from reoccuring event (if recurring_event_id is provided)")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
    async def list_events(self, interaction: Interaction, recurring_event_id: Optional[int] = None):
        await interaction.response.defer()
        
        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if recurring_event_id is None:
            async def page_generator() -> PageIterator:
                events = await fetch_events(rubric.session_id, rubric.email)
                
                for event in events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id}) - {'Recurring' if event.is_recurring else 'One-time'}",
                        value=f"Time: {event.event_time}")
            view = await PaginationView.create(
                interaction, page_generator(), title="Events", description="List of events")
            await view.wait()
        else:
            async def page_generator() -> PageIterator:
                events = await fetch_recurring_event_details(rubric.session_id, rubric.email, recurring_event_id)
                
                for event in events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id})",
                        value=f"Time: {event.event_start_time} - {event.event_end_time}")
            view = await PaginationView.create(
                interaction, page_generator(), title=f"Events of Recurring Event {recurring_event_id}", description="List of events")
            await view.wait()
    
    @app_commands.command(name="submit_activity_form", description="Submit activity form")
    @app_commands.checks.has_permissions(administrator=True)
    async def submit_activity_form(self, interaction: Interaction, event_id: int):
       await interaction.response.send_modal(SubmissionModalPart1(event_id))
    
    @app_commands.command(name="set_default_form", description="Sets default form to use for events")
    @app_commands.describe(form_link="Google form link")
    @app_commands.checks.has_permissions(administrator=True)
    async def set_default_form(self, interaction: Interaction, form_link: str):
        await interaction.response.defer()
        
        if not form_link.startswith("https://docs.google.com/forms/d/"):
            await interaction.followup.send(
                embed=error_embed("Link must be in the form of `https://docs.google.com/forms/d/...`")
            )
            return
        
        form_id = form_link\
                        .removeprefix("https://docs.google.com/forms/d/")\
                        .removeprefix("e/")\
                        .removesuffix("/viewform")\
                        .removesuffix("/edit")
        
        if not form_id:
            await interaction.followup.send(embed=error_embed("Invalid form link"))
            return
        
        guild_id = interaction.guild.id
        rubric = await database.rubrics.get_by_id(guild_id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return
        
        if rubric.default_form_id:
            try:
                delete_file_from_drive(rubric.default_form_id)
            except GoogleHttpError:
                logging.warning(f"Unable to delete default form id: {rubric.default_form_id}")
        
        try:
            copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(embed=error_embed("Invalid form link"))
            return
        
        rubric.default_form_id = form_id
        await database.rubrics.update_by_id(guild_id, rubric)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))
    
    @app_commands.command(name="run_event")
    async def run_event(self, interaction: Interaction, form_link: str):
        pass
    
    @staticmethod
    async def __create_membership_embed(rubric_info: RubricConfig):
        return Embed(
            title=rubric_info.title,
            description=rubric_info.content.replace("%d", await fetch_membership_count(rubric_info.session_id, rubric_info.email)),
            color=rubric_info.color  # ceebs making colors an option
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(Rubric(bot))
