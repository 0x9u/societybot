from discord.ext import commands
from discord import (
    app_commands,
    Interaction,
    TextChannel,
    Embed,
    Color,
    Attachment,
    EntityType,
    PrivacyLevel,
    File
)

from googleapiclient.errors import HttpError as GoogleHttpError

from typing import Optional, List

import asyncio

import logging

import qrcode
import io

from datetime import datetime

from database import database, Permission, SocietyConfig, Transaction

from utils.embeds import success_embed, error_embed, inquiry_embed, fail_embed
from utils.google import (
    copy_shared_file_to_drive,
    delete_file_from_drive,
    create_default_google_form,
    generate_form_link,
    upload_file_to_drive
)
from utils.permissions import has_permission
from utils.transformers import DateTimeInput
from utils.rubric import (
    fetch_events,
    fetch_recurring_event_details,
    fetch_specific_event,
    RubricAPIError
)
from views import PaginationView, PageIterator, Page
from modals.rubric import SubmissionModalPart1
from utils.receipts import process_receipt


class FormIDTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str):
        if not value.startswith("https://docs.google.com/forms/d/"):
            raise app_commands.TransformError(
                "Link must be in the form of `https://docs.google.com/forms/d/...`")
        value = value.removeprefix("https://docs.google.com/forms/d/")\
            .removeprefix("e/")\
            .removesuffix("/viewform")\
            .removesuffix("/edit")
        if not value:
            raise app_commands.TransformError(
                "Link must be in the form of `https://docs.google.com/forms/d/...`")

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
                          extras={"permission": Permission.EXEC})
    @app_commands.rename(form_id="form_link")
    @app_commands.describe(form_link="Google form link")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_default_form(self, interaction: Interaction, form_id: FormIDInput):
        await interaction.response.defer()

        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)

        if society.default_form_id:
            try:
                await delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete default form id: {society.default_form_id}")

        try:
            default_id = copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(embed=error_embed("Invalid form link"))
            return

        society.default_form_id = default_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))

    @app_commands.command(name="set_form", description="Sets form to use specifically for an event",
                          extras={"permission": Permission.EVENT})
    @app_commands.rename(form_id="form_link")
    @app_commands.describe(form_link="Google form link")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def set_form(self, interaction: Interaction, form_id: FormIDInput, event_id: str):
        await interaction.response.defer()
        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)

        if event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if society.form_id_lookup[event_id]:
            try:
                await delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete form id: {society.form_id_lookup[event_id]}")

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
                          extras={"permission": Permission.EVENT})
    @has_permission(Permission.EVENT)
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
    
    # TODO: create event

    @app_commands.command(name="add_event_form_editor", description="Add event form editor.",
                          extras={"permission": Permission.EVENT})
    @app_commands.describe(event_email="Editor's email address to add.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def add_event_form_editor(self, interaction: Interaction, event_email: str):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)

        form_editors = set(society.form_editors)
        form_editors.add(event_email.lower())

        society.form_editors = list(form_editors)
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Event form editor has been added"))

    @app_commands.command(name="remove_event_form_editor", description="Remove event form editor.",
                          extras={"permission": Permission.EVENT})
    @app_commands.describe(event_email="Editor's email address to remove.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def remove_event_form_editor(self, interaction: Interaction, event_email: str):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)

        form_editors = set(society.form_editors)
        form_editors.discard(event_email.lower())

        society.form_editors = list(form_editors)
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Event form editor has been removed"))

    @app_commands.command(name="list_event_form_editors", description="Set default form.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def list_event_form_editors(self, interaction: Interaction):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)

        async def page_generator() -> PageIterator:
            for form_editor in society.form_editors:
                yield Page(
                    name=f"{form_editor}",
                    value=f"")

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Event form editors",
            description="List of event form editors"
        )
        await view.wait()

    @app_commands.command(name="prepare_event",
                          description="Prepares event by setting up event for accounting and creating discord event.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str):
        await interaction.response.defer()

        if not event_id.isnumeric():
            await interaction.followup.send(embed=error_embed("Event id must be a number."))
            return

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except RubricAPIError:
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        assert interaction.guild is not None

        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)
        if society.discord_event_id_lookup.get(event_id):
            old_discord_event = await interaction.guild.fetch_scheduled_event(society.discord_event_id_lookup[event_id])
            await old_discord_event.delete()

        discord_event = await interaction.guild.create_scheduled_event(
            name=event.event_name,
            description=event.event_description,
            start_time=event.event_start_time,
            end_time=event.event_end_time,
            entity_type=EntityType.external,
            location=event.event_address,
            privacy_level=PrivacyLevel.guild_only
        )

        society.discord_event_id_lookup[event_id] = discord_event.id
        society.receipts_lookup[event_id] = []

        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.response.send_message(embed=success_embed("Event has been prepared."))

    @app_commands.command(name="run_event", description="Run event.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: str):
        await interaction.response.defer()

        if not event_id.isnumeric():
            await interaction.followup.send(embed=error_embed("Event id must be a number."))
            return

        # create qr code,
        # create google form

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id)
        if not society or not society.default_form_id:
            await interaction.followup.send(
                embed=error_embed(
                    "Please setup the default form first first. HINT: Use `/society set_default_form <form_link>`"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except RubricAPIError:
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        default_form_id = society.default_form_id

        try:
            if event_id in society.form_id_lookup:
                await delete_file_from_drive(society.form_id_lookup[event_id])
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete old form id: {society.form_id_lookup[event_id]}")

        form_id = create_default_google_form(
            event.event_name, default_form_id, society.form_editors)

        form_link = generate_form_link(form_id)
        buf = io.BytesIO()

        qrcode.make(form_link).save(buf, format="PNG")
        buf.seek(0)
        qrcode_file = File(buf, filename="qrcode.png")

        society.form_id_lookup[event_id] = form_id
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)

        await interaction.followup.send(file=qrcode_file, embed=success_embed(f"[Form Link]({form_link}) and QR code have been generated."))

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
    async def add_expense(self, interaction: Interaction,
                          receipts: List[Attachment],
                          category: str,
                          event_id: Optional[str] = None,
                          portfolio: Optional[str] = None):
        await interaction.response.defer()

        # NOTE: this will financial ledger, subcomm portfolio, and events

        if event_id is not None and not event_id.isnumeric():
            await interaction.followup.send(embed=error_embed("Event id must be a number."))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id is not None and event_id not in society.receipts_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        # for now assuming event
        # TODO: global and portfolio

        receipt_tasks = [process_receipt(receipt) for receipt in receipts]
        reciept_data = await asyncio.gather(*receipt_tasks)

        # TODO: show preview of receipt data
        # TODO: upload into database
        
        transaction_ids = []
        transactions = []
        for receipt in reciept_data:
            transactions.append(Transaction(amount=receipt["cost"],
                                      description=receipt["name"],
                                      date=datetime.fromisoformat(
                                          receipt["date"]),
                                      category=category,
                                      type="CR",
                                      portfolio=portfolio,
                                      event_id=event_id
            ))

        # preview
        async def page_generator() -> PageIterator:
            for transaction in transactions:
                yield Page(
                    name=f"{transaction.description} (ID: {transaction.id})",
                    value=f"Amount: {transaction.amount}\nDate: {transaction.date}\nCategory: {transaction.category}\nType: {transaction.type}")

        await interaction.followup.send(embed=success_embed("Receipts have been read, previewing..."))
        view = await PaginationView.create(
            interaction, page_generator(),
            title="Transactions Preview",
            description="List of transactions, to continue press stop or wait for timeout. "
                        "You can edit this later by running `/society edit_transactions <event_id>`"
        )
        await view.wait()

        # TODO: make a view for this (ConfirmationModal)
        await interaction.followup.send(embed=inquiry_embed("Would you like to add these receipts? (type Y or any key to cancel) (1 minute timeout)"))
        await interaction.client.wait_for("message", check=lambda m: m.author == interaction.user, timeout=60)
        if interaction.response.message.content.upper() != "Y":
            await interaction.followup.send(embed=fail_embed("Receipts not added"))
            return

        await interaction.followup.send(embed=success_embed("Adding receipts..."))

        # TODO: add receipt to google drive
        receipt_tasks = [upload_file_to_drive(receipt) for receipt in receipts]
        file_ids = await asyncio.gather(*receipt_tasks)

        for receipt in reciept_data:
            receipt["file_ids"] = file_ids

        society.receipts_lookup[event_id].append(file_ids)

        transaction_ids = []
        for transaction in transactions:    
            society.transactions[transaction.id] = transaction
            transaction_ids.append(transaction.id)

        if event_id is not None:
            society.event_transactions[event_id].append(transaction_ids)
        else:
            society.ledger_transactions[event_id].append(transaction_ids)

        if portfolio is not None:
            society.portfolio_transactions[portfolio].append(transaction_ids)

        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Receipts have been added"))

    @app_commands.command(name="add_income", description="Add income.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in INCOME_CATEGORY_LABELS])
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_income(self,
                         interaction: Interaction,
                         time: DateTimeInput,
                         cost: int,
                         description: str,
                         category: str,
                         event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()

        if event_id is not None and not event_id.isnumeric():
            await interaction.followup.send(embed=error_embed("Event id must be a number."))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id is not None and event_id not in society.receipts_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        transaction = Transaction(amount=cost,
                                  description=description,
                                  date=time,
                                  category=category,
                                  type="DR",
                                  portfolio=portfolio,
                                  event_id=event_id
                                  )

        society.transactions[transaction.id] = transaction

        if event_id is not None:
            society.event_transactions[event_id].append(transaction.id)
        else:
            society.ledger_transactions[event_id].append(transaction.id)

        if portfolio is not None:
            society.portfolio_transactions[portfolio].append(transaction.id)

        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Income has been added"))

    @app_commands.command(name="list_transactions", description="List transactions.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction, event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id is not None and event_id not in society.receipts_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        async def page_generator() -> PageIterator:
            transaction_ids = (society.event_transactions[event_id] if event_id is not None
                               else society.portfolio_transactions[portfolio] if portfolio is not None
                               else society.ledger_transactions[event_id]
                               )

            for transaction_id in transaction_ids:
                transaction = society.transactions[transaction_id]
                yield Page(
                    name=f"{transaction.description} (ID: {transaction.id})",
                    value=f"Amount: {transaction.amount}\nDate: {transaction.date}\nCategory: {transaction.category}\nType: {transaction.type}")

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Transactions",
            description="List of transactions for " + (
                f"event {event_id}" if event_id is not None
                else f"portfolio {portfolio}" if portfolio is not None
                else "global ledger")
        )
        await view.wait()

    @app_commands.command(name="edit_transactions", description="Edit transactions.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transaction(self, interaction: Interaction,
                               transaction_id: str,
                               amount: Optional[int] = None,
                               description: Optional[str] = None,
                               date: Optional[DateTimeInput] = None,
                               category: Optional[str] = None,
                               ):
        await interaction.response.defer()
        if amount is None and description is None and date is None and category is None:
            await interaction.followup.send(embed=error_embed("You need to provide at least one field to edit"))
            return
        
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if transaction_id not in society.transactions:
            await interaction.followup.send(embed=error_embed("Transaction not found"))
            return
        
        if amount is not None:
            society.transactions[transaction_id].amount = amount
        if description is not None:
            society.transactions[transaction_id].description = description
        if date is not None:
            society.transactions[transaction_id].date = date
        if category is not None:
            society.transactions[transaction_id].category = category

        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Transaction has been edited"))
    
    @app_commands.command(name="delete_transaction", description="Delete transaction.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def delete_transaction(self, interaction: Interaction, transaction_id: str):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if transaction_id not in society.transactions:
            await interaction.followup.send(embed=error_embed("Transaction not found"))
            return
        
        transaction = society.transactions[transaction_id]
        del society.transactions[transaction_id]
        
        if transaction.event_id is not None:
            society.event_transactions[transaction.event_id].remove(transaction_id)
        else:
            society.ledger_transactions[transaction.event_id].remove(transaction_id)
        
        if transaction.portfolio is not None:
            society.portfolio_transactions[transaction.portfolio].remove(transaction_id)
        
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Transaction has been deleted"))
    
    # TODO: bulk edit transactions

    @app_commands.command(name="export_ledger",
                          description="Export accounting data to a spreadsheet",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    async def export_ledger(self, interaction: Interaction, event_id: Optional[str] = None, portfolio: Optional[str] = None):
        await interaction.response.defer()
    
    # TODO: cull transactions (annual transactions, etc)


async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
