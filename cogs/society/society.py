from discord.ext import commands
from utils.categories import SOCIETY
from discord import (
    app_commands,
    Interaction,
    EntityType,
    PrivacyLevel,
    File,
    NotFound,
    Embed,
    Color
)

import logging
import asyncio

from datetime import datetime
from zoneinfo import ZoneInfo

from collections import deque

from database import database, Permission, SocietyConfig

from utils.embeds import success_embed, error_embed
from utils.society.google import (
    GoogleHttpError,
    delete_file_from_drive,
    download_file_from_drive,
    fetch_form_responses,
    responses_to_excel
)
from utils.permissions import has_permission
from utils.society.rubric import (
    fetch_events,
    fetch_recurring_event_details,
    fetch_specific_event,
    RubricAPIError
)
from views import PaginationView, PageGenerator, Page
from utils.society.society import (
    export_income_and_expenditure_spreadsheet,
    calculate_owings,
    owing_line,
    parse_zids,
    verified_zids,
    recent_event_ids,
    event_id_autocomplete,
    attendance_records
)


async def delete_quietly(file_id: str) -> None:
    try:
        await delete_file_from_drive(file_id)
    except GoogleHttpError:
        logging.warning(f"Unable to delete file id: {file_id}")

class Society(commands.GroupCog, name="society", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="list_events",
                        description="List events or list events created from reoccuring event (if recurring_event_id is provided)",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
    async def list_events(self, interaction: Interaction, recurring_event_id: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if recurring_event_id is None:
            async def page_generator() -> PageGenerator:
                events = await fetch_events(rubric.session_id, rubric.society_id)

                for event in events:
                    status = "Uninitiated"
                    str_event_id = str(event.event_id)
                    if str_event_id in society.form_id_lookup:
                        status = "Running"
                    elif str_event_id in society.event_transactions:
                        status = "Prepared"
                    
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id}) - {'Recurring' if event.is_recurring else 'One-time'}",
                        value=
                              f"Time: {event.event_time.strftime('%d/%m/%Y %H:%M')}"
                              f"\nStatus: **{status}**"
                              + (f"\n[Rubric Event URL]({event.purchase_url})" if event.purchase_url else ""))
            view = await PaginationView.create(
                interaction, page_generator(), title="Events", description="List of events")
            await view.wait()
        else:
            if not recurring_event_id.isdigit():
                await interaction.followup.send(embed=error_embed("Invalid recurring event id."))
                return
            series_id = int(recurring_event_id)

            async def page_generator() -> PageGenerator:
                events = await fetch_recurring_event_details(rubric.session_id, rubric.society_id, series_id)

                for event in events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id})",
                        value=f"Time: {event.event_start_time} - {event.event_end_time}")
            view = await PaginationView.create(
                interaction, page_generator(), 
                title=f"Events of Recurring Event {recurring_event_id}", description="List of events")
            await view.wait()

    @app_commands.command(name="prepare_event",
                        description="Prepares event by setting up event for accounting"
                        " and creating discord event.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to prepare.",
                           create_discord_event="Create discord event (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str, create_discord_event: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id."))
            return
        
        if str(event.society_id) != rubric.society_id:
            await interaction.followup.send(embed=error_embed("You're not the owner of this event!"))
            return
        
        if event.event_start_time < datetime.now(ZoneInfo("Australia/Sydney")):
            await interaction.followup.send(embed=error_embed("Event has already started."))
            return
        
        if event.event_end_time is None:
            await interaction.followup.send(embed=error_embed("Event has no end time."))
            return

        if event.event_end_time < datetime.now(ZoneInfo("Australia/Sydney")):
            await interaction.followup.send(embed=error_embed("Event has already ended."))
            return
        
        # 5 year check
        if event.event_end_time.year - event.event_start_time.year > 5:
            await interaction.followup.send(embed=error_embed("Event cannot be more than 5 years long."))
            return

        discord_event_id = None
        if create_discord_event:
            discord_event = await interaction.guild.create_scheduled_event(
                name=event.event_name,
                description=(
                    event.event_description[:997] + "..."
                    if len(event.event_description) > 1000 else event.event_description),
                start_time=event.event_start_time,
                end_time=event.event_end_time,
                entity_type=EntityType.external,
                location=event.event_address,
                privacy_level=PrivacyLevel.guild_only
            )
            discord_event_id = discord_event.id
        
        society = await database.society.prepare_event(interaction.guild.id, event_id, discord_event_id)
        try:
            old_discord_event_id = society.discord_event_id_lookup.get(event_id)
            if old_discord_event_id is not None:
                old_discord_event = await interaction.guild.fetch_scheduled_event(old_discord_event_id)
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Couldn't delete discord event for event {event_id}.")
        
        # make most recent
        if (event.event_name, event_id) in recent_event_ids[interaction.guild.id]:
            recent_event_ids[interaction.guild.id].remove((event.event_name, event_id))
        
        recent_event_ids[interaction.guild.id].appendleft((event.event_name, event_id))

        await interaction.followup.send(embed=success_embed("Event has been prepared."))
    
    @app_commands.command(name="commit_event",
                        description="Commit event, copies all transactions to ledger"
                        " (unless false) and returns event summary.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(event_id="Event ID to commit.",
                           push_to_ledger="Push to ledger (Default: True)")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def commit_event(self, interaction: Interaction, event_id: str, push_to_ledger: bool = True):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        
        if event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return
        
        if event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("No attendance form detected.\n"
                "You need to run `/attendance run_event <event_id>` to generate attendance"))
            return

        transactions = [
            society.transactions[transaction_id]
                for transaction_id in society.event_transactions[event_id]
        ]            
        
        receipt_ids = society.receipts_lookup.get(event_id, [])
        attendance_records, transactions_spreadsheet, receipt_files, members = await asyncio.gather(
            attendance_records(interaction.guild.id, society, event_id),
            export_income_and_expenditure_spreadsheet(
                transactions,
                f"{interaction.guild.name} (Event {event_id})",
                society.financial_year_end,
                society.financial_year),
            asyncio.gather(*(download_file_from_drive(file_id) for file_id in receipt_ids)),
            verified_zids(interaction.guild.id))
        attendance_spreadsheet = await responses_to_excel(attendance_records)

        summary_embed = Embed(
            title="Event Summary",
            color=Color.blurple(),
            description=f"{len(transactions)} Transactions have "
            + ("**not** " if not push_to_ledger else "") + "been pushed to ledger."
        )
        zids, invalid_zids = parse_zids(attendance_records)
        summary_embed.add_field(
            name="Attendance",
            value=f"{len(attendance_records)} responses"
            f"\n{len(zids)} unique valid zIDs"
            f"\n{len(zids & members)} verified members"
            + (f"\n{invalid_zids} missing/invalid zIDs" if invalid_zids else ""),
            inline=False)
        if owings := calculate_owings(transactions):
            summary_embed.add_field(
                name="Owing",
                value="\n".join(owing_line(p, a) for p, a in owings.items())[:1024],
                inline=False)
        
        spreadsheets = [
            File(attendance_spreadsheet, "Attendance Spreadsheet.xlsx"),
            File(transactions_spreadsheet, "Transactions Spreadsheet.xlsx"),
        ]
        
        if push_to_ledger:
            await database.society.commit_events_to_ledger(interaction.guild.id, society, event_id)
        
        await interaction.followup.send(
            embed=summary_embed,
            files=spreadsheets,
        )
                
        for receipt_id, (receipt_file, file_name) in zip(receipt_ids, receipt_files, strict=True):
            transaction_id = society.receipt_transaction_lookup.get(receipt_id)
            if transaction_id is None:
                logging.warning("Transaction id for receipt not found, skipping...")
                continue
            
            transaction = society.transactions.get(transaction_id)
            if transaction is None:
                # if somehow that happens
                logging.warning("Transaction not found, skipping...")
                continue
            
            receipt_embed = Embed(
                title=f"Receipt {file_name} (ID: {receipt_id})",
                color=Color.blurple(),
                description=transaction.description
            )
            
            await interaction.followup.send(
                embed=receipt_embed,
                file=File(receipt_file, file_name),
                ephemeral=True
            )
    
    @app_commands.command(name="cull_event",
                        description="Cull event. Removes all transactions not in ledger,"
                        " deletes all receipts, and removes form.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(event_id="Event ID to cull.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def cull_event(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.cull_event(interaction.guild.id, event_id)
        
        if society is None:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return

        transactions = [society.transactions[t] for t in society.event_transactions[event_id]]
        file_ids = [society.form_id_lookup.get(event_id), *(t.receipt_id for t in transactions)]
        await asyncio.gather(*(delete_quietly(f) for f in file_ids if f is not None))

        # delete discord event
        try:
            if society.discord_event_id_lookup.get(event_id):
                old_discord_event = await interaction.guild.fetch_scheduled_event(society.discord_event_id_lookup[event_id])
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Unable to delete event id: {society.discord_event_id_lookup[event_id]}")

        history = recent_event_ids[interaction.guild.id]
        recent_event_ids[interaction.guild.id] = deque(
            filter(lambda x: x[1] != event_id, history), maxlen=history.maxlen)

        await interaction.followup.send(embed=success_embed("Event has been culled."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
