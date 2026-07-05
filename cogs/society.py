from discord.ext import commands
from discord import app_commands, Interaction, TextChannel, Embed, Color, Attachment

from googleapiclient.errors import HttpError as GoogleHttpError

from typing import Optional, List

import logging

from database import database, Permission, SocietyConfig

from utils.embeds import success_embed, error_embed
from utils.google import copy_shared_file_to_drive, delete_file_from_drive
from utils.permissions import has_permission
from utils.transformers import DateTimeInput
from utils.rubric import fetch_events, fetch_recurring_event_details
from views import PaginationView, PageIterator, Page
from modals.rubric import SubmissionModalPart1

class FormIDTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str):
        if not value.startswith("https://docs.google.com/forms/d/"):
            raise app_commands.TransformError("Link must be in the form of `https://docs.google.com/forms/d/...`")
        value = value.removeprefix("https://docs.google.com/forms/d/")\
                        .removeprefix("e/")\
                        .removesuffix("/viewform")\
                        .removesuffix("/edit")
        if not value:
            raise app_commands.TransformError("Link must be in the form of `https://docs.google.com/forms/d/...`")
        
        return value

type FormIDInput = app_commands.Transform[str, FormIDTransformer]

EXPENSE_CATEGORY_LABELS = [
    "Food/Non-Alcoholic Drinks",
    "Equipment",
    "Booking/Venue Hire",
    "Merchandise",
    "Administrative Costs",
    "Alcohol",
    "Other",
    "Disposable Equipment"
]

INCOME_CATEGORY_LABELS = [
    "Sales",
    "Merchandise",
    "Arc Grants",
    "Membership fees",
    "Sponsorship",
    "Other"
]

class Society(commands.GroupCog, name="society"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="set_default_form", description="Sets default form to use for events",
                          extras={"permission": Permission.FORM})
    @app_commands.rename(form_id="form_link")
    @app_commands.describe(form_link="Google form link")
    @app_commands.guild_only()
    @has_permission(Permission.FORM)
    async def set_default_form(self, interaction: Interaction, form_id : FormIDInput):
        await interaction.response.defer()
                
        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)
        
        if society.default_form_id:
            try:
                delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(f"Unable to delete default form id: {society.default_form_id}")
        
        try:
            default_id = copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(embed=error_embed("Invalid form link"))
            return
        
        society.default_form_id = default_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))
    
    @app_commands.command(name="set_form", description="Sets form to use specifically for an event",
                          extras={"permission": Permission.FORM})
    @app_commands.rename(form_id="form_link")
    @app_commands.describe(form_link="Google form link")
    @app_commands.guild_only()
    @has_permission(Permission.FORM)
    async def set_form(self, interaction: Interaction, form_id : FormIDInput, event_id : str):
        await interaction.response.defer()
        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)
        
        if event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if society.form_id_lookup[event_id]:
            try:
                delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(f"Unable to delete form id: {society.form_id_lookup[event_id]}")
        
        try:
            form_id = copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(embed=error_embed("Invalid form link"))
            return
        
        society.form_id_lookup[event_id] = form_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Form link has been set"))
    
    @app_commands.command(name="list_events",
                          description="List events or list events created from reoccuring event (if recurring_event_id is provided)",
                          extras={"permission": Permission.RUBRIC})
    @has_permission(Permission.RUBRIC)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
    async def list_events(self, interaction: Interaction, recurring_event_id: Optional[str] = None):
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
            # hardcoded to be like this until we make providers
            if not recurring_event_id.isnumeric():
                await interaction.followup.send(embed=error_embed("Recurring event id must be a number"))
                return
            
            async def page_generator() -> PageIterator:
                events = await fetch_recurring_event_details(rubric.session_id, rubric.email, recurring_event_id)
                
                for event in events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id})",
                        value=f"Time: {event.event_start_time} - {event.event_end_time}")
            view = await PaginationView.create(
                interaction, page_generator(), title=f"Events of Recurring Event {recurring_event_id}", description="List of events")
            await view.wait()       
    
    @app_commands.command(name="prepare_event", description="Prepare event.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str):
        await interaction.response.defer()
    
    @app_commands.command(name="run_event", description="Run event.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: str):
        await interaction.response.defer()
    
    @app_commands.command(name="end_event", description="Finish event, all transactions associated with event ",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def end_event(self, interaction: Interaction, event_id: str):
        await interaction.response.send_modal(SubmissionModalPart1(event_id))
    
    @app_commands.command(name="add_expense", description="Add expense.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_expense(self, interaction: Interaction, receipts: List[Attachment], category : str, event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()
    
    @app_commands.command(name="add_income", description="Add income.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in INCOME_CATEGORY_LABELS])
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_income(self, interaction: Interaction, time: DateTimeInput, cost: int, category: str, event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()
    
    @app_commands.command(name="list_transactions", description="List transactions.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction, event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()
    
    @app_commands.command(name="edit_transactions", description="Edit transactions.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transactions(self, interaction: Interaction, event_id: Optional[str] = None, portfolio: Optional[str] = None, transactions: Optional[Attachment] = None):
        await interaction.response.defer()
        # should return a text file
        # user edits text file and this replaces transactions for global/portfolio/events

    @app_commands.command(name="export_annual_ledger",
                          description="Export accounting data to a spreadsheet",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    async def export_annual_ledger(self, interaction: Interaction):
        await interaction.response.defer()
    
    @app_commands.command(name="export_event_ledger",
                          description="Export ledger from event to a spreadsheet",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    async def export_monthly_ledger(self, interaction: Interaction):
        await interaction.response.defer()
    
    @app_commands.command(name="export_portfolio_ledger",
                          description="Export ledger from portfolio to a spreadsheet",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    async def export_portfolio_ledger(self, interaction: Interaction):
        await interaction.response.defer()

async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
