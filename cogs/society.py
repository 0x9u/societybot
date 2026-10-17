from discord.ext import commands
from discord import (
    app_commands,
    Interaction,
    Attachment,
    EntityType,
    PrivacyLevel,
    File,
    NotFound,
    Embed,
    Color
)

import logging

import qrcode
import io

from dateutil import parser
from datetime import datetime, date
from decimal import Decimal
from typing import Literal, cast
from zoneinfo import ZoneInfo


from collections import defaultdict, deque

from database import database, Permission, SocietyConfig, Transaction

from utils.embeds import success_embed, error_embed, inquiry_embed
from utils.google import (
    GoogleHttpError,
    copy_shared_file_to_drive,
    delete_file_from_drive,
    create_default_google_form,
    generate_form_link,
    upload_file_to_drive,
    download_file_from_drive,
    get_google_drive_email,
    retrieve_form_responses
)
from utils.permissions import has_permission
from utils.rubric import (
    fetch_events,
    fetch_recurring_event_details,
    fetch_specific_event,
    RubricAPIError
)
from views import PaginationView, PageGenerator, Page, TransactionConfirmView
from utils.receipts import process_receipt
from utils.society import (
    export_income_and_expenditure_spreadsheet,
    bundle_receipts_to_zip,
    FormIDInput,
    PortfolioInput,
    PortfolioOptionalInput
)
from utils.email import EMAIL_REGEX
from modals.society import TransactionForm, EXPENSE_CATEGORY_LABELS

# cache for autocomplete lookup
recent_event_ids : dict[int, deque[tuple[str, str]]] = defaultdict(lambda: deque(maxlen=25))

# TODO: holy crap 24 commands all together, I really need to split this up
# TODO: command to set financial year :skull: (hardest and I cant be fucked)
class Society(commands.GroupCog, name="society"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="get_shareable_email", description="Get email to share form with",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_shareable_email(self, interaction: Interaction):
        await interaction.response.defer()
        email = await get_google_drive_email()
        await interaction.followup.send(embed=success_embed(f"Email: {email}"))

    @app_commands.command(name="set_default_form", description="Sets default form to use for events",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_default_form(self, interaction: Interaction, form_id: FormIDInput):
        assert interaction.guild is not None
        await interaction.response.defer()

        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)

        if society.default_form_id:
            try:
                await delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete default form id: {society.default_form_id}")

        try:
            default_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        # NOTE: this is fine, its atomic
        society.default_form_id = default_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))

    @app_commands.command(name="set_form", description="Sets form to use specifically for an event",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def set_form(self, interaction: Interaction, form_id: FormIDInput, event_id: str):
        assert interaction.guild is not None
        
        await interaction.response.defer()
        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)

        if event_id not in society.event_transactions:
            await interaction.followup.send(
                embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if society.form_id_lookup.get(event_id):
            try:
                await delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete form id: {society.form_id_lookup[event_id]}")

        try:
            form_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        await database.society.set_form_id_for_event(guild_id, event_id, form_id)
        await interaction.followup.send(
            embed=success_embed("Form link has been set."
                                f" Run `/society run_event {event_id}` to generate the QR code for the new form."))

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
                events = await fetch_events(rubric.session_id, rubric.email)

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
                events = await fetch_recurring_event_details(rubric.session_id, rubric.email, series_id)

                for event in events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id})",
                        value=f"Time: {event.event_start_time} - {event.event_end_time}")
            view = await PaginationView.create(
                interaction, page_generator(), 
                title=f"Events of Recurring Event {recurring_event_id}", description="List of events")
            await view.wait()

    @app_commands.command(name="add_event_form_editor", description="Add event form editor.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(email="Editor's email address to add.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def add_event_form_editor(self, interaction: Interaction, email: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if EMAIL_REGEX.match(email) is None:
            await interaction.followup.send(
                embed=error_embed("Invalid email."))
            return
        await database.society.add_form_editor(interaction.guild.id, email)
        await interaction.followup.send(
            embed=success_embed("Event form editor has been added.\n"
                                "**NOTE:** For any created event, you will need"
                                " to run `/society prepare_event <event_id>` again"
                                "to ensure its shared with the editor's email."))

    @app_commands.command(name="remove_event_form_editor", description="Remove event form editor.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(email="Editor's email address to remove.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def remove_event_form_editor(self, interaction: Interaction, email: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        await database.society.remove_form_editor(interaction.guild.id, email)
        await interaction.followup.send(
            embed=success_embed("Event form editor has been removed."
                                "**NOTE:** For any created event, you will need to run `/society prepare_event <event_id>` again"
                                "to ensure the editor's email is removed or"
                                "you can remove the email manually from the form if you have access."))

    @app_commands.command(name="list_event_form_editors", description="Set default form.",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def list_event_form_editors(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        async def page_generator() -> PageGenerator:
            for form_editor in society.form_editors:
                yield Page(
                    name=f"{form_editor}",
                    value=f"")

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Event form editors",
            description="List of event form editors."
        )
        await view.wait()

    @app_commands.command(name="prepare_event",
                        description="Prepares event by setting up event for accounting"
                        " and creating discord event.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to prepare.",
                           create_discord_event="Create discord event (Default: False).")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str, create_discord_event: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id."))
            return
        
        if event.society_email != rubric.email:
            await interaction.followup.send(embed=error_embed("You are not the owner of this event."))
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
    
    @app_commands.command(name="run_event", description="Run event.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to run.",
                           replace="Replace existing form (Default: False).")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: str, replace: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer()

        # create qr code,
        # create google form

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        default_form_id = society.default_form_id
        if default_form_id is None and (replace or event_id not in society.form_id_lookup):
            await interaction.followup.send(embed=error_embed("You need to run `/society set_default_form` first"))
            return

        try:
            if event_id in society.form_id_lookup and replace:
                await delete_file_from_drive(society.form_id_lookup[event_id])
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete old form id: {society.form_id_lookup[event_id]}")

        form_id: str
        if default_form_id is not None and (replace or event_id not in society.form_id_lookup):
            form_id = await create_default_google_form(
                event.event_name, default_form_id, society.form_editors)
        else:
            form_id = society.form_id_lookup[event_id]

        form_link = await generate_form_link(form_id)
        buf = io.BytesIO()

        qrcode.make(form_link).save(buf, format="PNG")
        buf.seek(0)
        qrcode_file = File(buf, filename="qrcode.png")

        await database.society.set_form_id_for_event(interaction.guild.id, event_id, form_id)

        await interaction.followup.send(file=qrcode_file,
                    embed=success_embed(f"[Form Link]({form_link}) and QR code have been generated."))
    
    @app_commands.command(name="get_attendance_spreadsheet",
                        description="Retrieve attendance spreadsheet for given event ID.",
                        extras={"permission" : Permission.EVENT})
    @app_commands.describe(event_id="Event ID to get spreadsheet for.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_attendance_spreadsheet(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        
        society = await database.society.get_by_id(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("You need to run `/society prepare_event <event_id>` first or"
                                  " run `/society run_event <event_id>` first (if you already ran `prepare_event`)."))
            return
        
        form_id = society.form_id_lookup[event_id]
        attendance_file = await retrieve_form_responses(form_id)
        await interaction.followup.send(
            embed=success_embed(f"Retrieved attendance spreadsheet for event ID: {event_id}"),
            file=File(attendance_file, "Attendance Spreadsheet.xlsx")
        )

    @app_commands.command(name="commit_event",
                        description="Commit event, copies all transactions to ledger"
                        " (unless false) and returns event summary.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(event_id="Event ID to commit.",
                           push_to_ledger="Push to ledger (Default: True)")
    @app_commands.guild_only()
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
                "You need to run `/society run_event <event_id>` to generate attendance"))
            return

        transactions = [
            society.transactions[transaction_id]
                for transaction_id in society.event_transactions[event_id]
        ]            
        
        attendance_spreadsheet = await retrieve_form_responses(society.form_id_lookup[event_id])

        transactions_spreadsheet = await export_income_and_expenditure_spreadsheet(
            transactions,
            f"{interaction.guild.name} (Event {event_id})",
            society.financial_year_end,
            society.financial_year)
        receipt_ids = society.receipts_lookup.get(event_id, [])
        receipt_files = [ await download_file_from_drive(file_id) for file_id in receipt_ids ]
        
        summary_embed = Embed(
            title="Event Summary",
            color=Color.blurple(),
            description=f"{len(transactions)} Transactions have "
            + ("**not** " if not push_to_ledger else "") + "been pushed to ledger."
        )
        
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
    @has_permission(Permission.EXEC)
    async def cull_event(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.cull_event(interaction.guild.id, event_id)
        
        if society is None:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return

        form_id = society.form_id_lookup[event_id]
        try:
            await delete_file_from_drive(form_id)
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete form id: {form_id}")
        
        # delete discord event
        try:
            if society.discord_event_id_lookup.get(event_id):
                old_discord_event = await interaction.guild.fetch_scheduled_event(society.discord_event_id_lookup[event_id])
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Unable to delete event id: {society.discord_event_id_lookup[event_id]}")

        for transaction_id in society.event_transactions.get(event_id, []):
            transaction = society.transactions[transaction_id]
            if transaction.receipt_id is None:
                continue
            try:
                await delete_file_from_drive(transaction.receipt_id)
            except GoogleHttpError:
                logging.warning(f"Unable to delete receipt: {transaction.receipt_id}")

        history = recent_event_ids[interaction.guild.id]
        recent_event_ids[interaction.guild.id] = deque(
            filter(lambda x: x[1] != event_id, history), maxlen=history.maxlen)

        await interaction.followup.send(embed=success_embed("Event has been culled."))

    @app_commands.command(name="add_expense", description="Add expense. (ONLY SUPPORTS ONE RECEIPT PER TRANSACTION)",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.describe(receipt="Receipt to add.",
                           category="Category of expense.",
                           event_id="Event ID to add to.",
                           portfolio="Portfolio to add to (if event is provided, it will only be added when committed).")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_expense(self, interaction: Interaction,
                        receipt: Attachment,
                        category: str,
                        event_id: str | None = None,
                        portfolio: PortfolioOptionalInput = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if receipt.content_type is None or not receipt.content_type.startswith("image"):
            await interaction.followup.send(embed=error_embed("Receipt must be an image."))
            return

        # NOTE: this will financial ledger, subcomm portfolio, and events

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if event_id is not None and event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if portfolio is not None and portfolio not in society.portfolio_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
            return

        # for now assuming event
        receipt_bytes = await receipt.read()
        receipt_data = await process_receipt(receipt_bytes)
        if isinstance(receipt_data, list):
            await interaction.followup.send(embed=error_embed("We currently only support one receipt at a time."))
            return

        try:
            # pydantic rejects datetimes with a time component for date fields
            receipt_date = parser.parse(receipt_data["transaction_date"], dayfirst=True).date()
        except (parser.ParserError, OverflowError, TypeError):
            receipt_date = date.today()

        description = ""
        for item in receipt_data.get("line_items") or []:
            if description:
                description += ", "
            description += f"{item['item_name']} x {item['item_quantity']} (Cost: {item['item_price']})"

        transaction = Transaction(
            amount=Decimal(receipt_data.get("total_amount") or "0.00"),
            gst_amount=Decimal(receipt_data.get("gst_amount") or "0.00"),
            description=description or "No description",
            date=receipt_date,
            category=category,
            type="DR",
            portfolio=portfolio,
            event_id=event_id
            # NOTE: receipt id added later below
        )
        
        user_id = interaction.user.id
        while True:
            await interaction.followup.send(
                embed=success_embed("**Transaction information:**"
                f"\nDescription: {transaction.description}"
                f"\nAmount: {transaction.amount}"
                f"\nDate: {transaction.date.strftime('%d/%m/%Y')}"
                f"\nCategory: {transaction.category}"
                f"\nGST Amount: {transaction.gst_amount}"),
                ephemeral=True)

            view = TransactionConfirmView(user_id, transaction)
            await interaction.followup.send(
                embed=inquiry_embed("Please confirm receipt information."),
                view=view,
                ephemeral=True)
            await view.wait()

            if view.cancelled:
                return
            if view.confirmed:
                break
            transaction = view.transaction
        
        await interaction.followup.send(embed=success_embed("Adding receipts..."), ephemeral=True)

        file_id = await upload_file_to_drive(
            io.BytesIO(receipt_bytes),
            receipt.filename,
            receipt.content_type,
            "receipts"
        )

        transaction.receipt_id = file_id
        if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
            await interaction.followup.send(embed=error_embed(err), ephemeral=True)
            await delete_file_from_drive(file_id)
            return

        await interaction.followup.send(embed=success_embed("Receipt has been added"), ephemeral=True)

    @app_commands.command(name="get_receipts", description="Get receipts.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(event_id="Event id or portfolio name to get receipts for.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def get_receipts(self, interaction: Interaction,
                        event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer()
        
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        
        if society.receipts_lookup.get(event_id) is None:
            await interaction.followup.send(embed=error_embed(f"Receipts not found for {event_id}"))
            return
        
        receipt_ids = society.receipts_lookup[event_id]
        
        # cant use gather, not thread safe
        receipt_files = [ await download_file_from_drive(file_id) for file_id in receipt_ids ]
        
        buffer = await bundle_receipts_to_zip(receipt_files)
        
        await interaction.followup.send(file=File(buffer, "receipts.zip"),
                                embed=success_embed(f"Receipts for {event_id} have been retrieved."))

    @app_commands.command(name="add_transaction", description="Add transaction.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(transaction_type=[
        app_commands.Choice(name="Income", value="CR"),
        app_commands.Choice(name="Expense", value="DR")
    ])
    @app_commands.describe(
                        transaction_type="Type of transaction.",
                        event_id="Event ID to add to.",
                        portfolio="Portfolio to add to (if event is provided, it will only be added when committed).")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_transaction(self,
                            interaction: Interaction,
                            transaction_type: str,
                            event_id: str | None = None,
                            portfolio: PortfolioOptionalInput = None):    
        assert interaction.guild is not None
        transaction = Transaction(type=cast(Literal["CR", "DR"], transaction_type),
                                portfolio=portfolio,
                                event_id=event_id
                                )

        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        await form.wait()
        
        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction))
            return
        
        if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
            await interaction.followup.send(embed=error_embed(err))
            return

        await interaction.followup.send(embed=success_embed("Transaction has been added"), ephemeral=True)

    @app_commands.command(
        name="list_transactions",
        description="List transactions. If multiple search parameters are provided,"
        " it will prioritize by the order.",
        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(
        event_id="Event id to list transactions for.",
        portfolio="Portfolio to list transactions for.",
        archive="Year to list transactions for.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction,
                                event_id: str | None = None,
                                portfolio: PortfolioOptionalInput = None,
                                archive: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if event_id is not None and event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return
        
        if archive is None and portfolio is not None and portfolio not in society.portfolio_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
            return
        
        async def page_generator() -> PageGenerator:
            transaction_ids = (society.event_transactions[event_id] if event_id is not None
                            else society.archive_portfolio_transactions.get(str(archive), {}).get(portfolio, [])
                                if portfolio is not None and archive is not None
                            else society.portfolio_transactions[portfolio] if portfolio is not None
                            else society.archive_transactions.get(str(archive), []) if archive is not None
                            else society.ledger_transactions
                            )

            for transaction_id in transaction_ids:
                transaction = society.transactions[transaction_id]
                yield Page(
                    name=f"(ID: {transaction.id})",
                    value=
                    f"Description: {transaction.description}"
                    f"\nAmount: {transaction.amount}"
                    f"\nDate: {transaction.date.strftime('%d/%m/%Y')}"
                    f"\nCategory: {transaction.category}"
                    f"\nType: {transaction.type}"
                    + (f"\nPortfolio: {transaction.portfolio}"
                       if transaction.portfolio is not None and portfolio is None else ""))
        
        view = await PaginationView.create(
            interaction, page_generator(),
            title="List of transactions for " + (
                f"event {event_id}" if event_id is not None
                else f"portfolio {portfolio}" if portfolio is not None
                else f"archived financial year {archive}" if archive is not None
                else "annual income and expenditure")
        )
        await view.wait()

    @app_commands.command(name="edit_transaction", description="Edit transaction.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(transaction_id="ID of transaction to edit.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transaction(self, interaction: Interaction,
                            transaction_id: str
                            ):
        assert interaction.guild is not None
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if transaction_id not in society.transactions:
            await interaction.response.send_message(embed=error_embed("Transaction not found"), ephemeral=True)
            return
        transaction = society.transactions[transaction_id]
        
        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        await form.wait()
        
        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction), ephemeral=True)
            return
                        
        await database.society.update_transaction(interaction.guild.id, transaction)
        await interaction.followup.send(embed=success_embed("Transaction has been edited."), ephemeral=True)

    @app_commands.command(name="delete_transaction", description="Delete transaction.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(transaction_id="ID of transaction to delete.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def delete_transaction(self, interaction: Interaction, transaction_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        transaction = await database.society.delete_transaction(interaction.guild.id, transaction_id)
        if transaction is None:
            await interaction.followup.send(embed=error_embed("Transaction not found."))
            return

        if transaction.receipt_id is not None:
            await delete_file_from_drive(transaction.receipt_id)

        await interaction.followup.send(embed=success_embed("Transaction has been deleted."))

    # TODO: bulk edit transactions (low priority)

    @app_commands.command(name="export_ie_spreadsheet",
                        description="Export accounting P&L to a spreadsheet.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(event_id="Event id to export P&L for.",
                           portfolio="Portfolio to export P&L for.",
                           archive="Financial year to export P&L for.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def export_ie_spreadsheet(self,
                                    interaction: Interaction,
                                    event_id: str | None = None,
                                    portfolio: PortfolioOptionalInput = None,
                                    archive: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        transactions: list[Transaction]
        if event_id is not None:
            if event_id not in society.event_transactions:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
                return

            transactions = [society.transactions[transaction_id]
                            for transaction_id in society.event_transactions[event_id]]
        elif archive is not None:
            str_archive = str(archive)
            if str_archive not in society.archive_transactions:
                await interaction.followup.send(embed=error_embed(f"Archive for year {archive} not found"))
                return
            
            transaction_ids : list[str]
            if portfolio is not None:
                if (str_archive not in society.archive_portfolio_transactions or 
                    portfolio not in society.archive_portfolio_transactions[str_archive]):
                    await interaction.followup.send(embed=error_embed(f"{portfolio} archive for year {archive} not found"))
                    return

                transaction_ids = society.archive_portfolio_transactions[str_archive][portfolio]
            else:
                transaction_ids = society.archive_transactions[str_archive]

            transactions = [society.transactions[transaction_id]
                            for transaction_id in transaction_ids]
        elif portfolio is not None:
            if portfolio not in society.portfolio_transactions:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
                return

            transactions = [society.transactions[transaction_id]
                            for transaction_id in society.portfolio_transactions[portfolio]]
        else:
            transactions = [society.transactions[transaction_id] for transaction_id in society.ledger_transactions]
        
        name : str
        if event_id is not None:
            name = f"{interaction.guild.name} (Event {event_id})"
        elif portfolio is not None:
            name = f"{interaction.guild.name} {portfolio.capitalize()} Portfolio"
        else:
            name = interaction.guild.name

        buffer = await export_income_and_expenditure_spreadsheet(
            transactions,
            name,
            society.financial_year_end,
            archive or society.financial_year)

        await interaction.followup.send(file=File(buffer, "transactions.xlsx"), embed=success_embed("Spreadsheet has been exported"))

    @app_commands.command(name="cull_transactions", description="Cull transactions for given archieved financial year.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(archive="Financial year to cull transactions for.",
                           portfolio="Portfolio to cull transactions for.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def cull_transactions(self, interaction: Interaction, archive: int, portfolio: PortfolioOptionalInput = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
                
        success = await database.society.cull_archived_transactions(interaction.guild.id, archive, portfolio)
        if not success:
            await interaction.followup.send(
                embed=error_embed(f"Archive for year {archive}"
                                  + ( f" and portfolio {portfolio}" if portfolio is not None else "")
                                  + " could not be found"))
            return
        
        await interaction.followup.send(
            embed=success_embed(f"Transactions have been culled for archive year {archive}"
            + (f" and portfolio {portfolio}" if portfolio is not None else "")
        ))
    
    @app_commands.command(name="create_portfolio",
                          description="Create portfolio.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(portfolio="Name of portfolio to create.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def create_portfolio(self, interaction: Interaction, portfolio: PortfolioInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        
        if isinstance(err := await database.society.create_portfolio(interaction.guild.id, portfolio), str):
            await interaction.followup.send(
                embed=error_embed(err))
            return
        
        await interaction.followup.send(
            embed=success_embed(f"Portfolio {portfolio} has been created"))
    
    @app_commands.command(name="delete_portfolio",
                          description="Delete portfolio.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(portfolio="Name of portfolio to delete.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def delete_portfolio(self, interaction: Interaction, portfolio: PortfolioInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if isinstance(err := await database.society.delete_portfolio(interaction.guild.id, portfolio), str):
            await interaction.followup.send(
                embed=error_embed(err))
            return
        
        await interaction.followup.send(
            embed=success_embed(f"Portfolio {portfolio} has been deleted"))
    
    @app_commands.command(name="list_portfolios",
                          description="List portfolios.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_portfolios(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        async def page_generator() -> PageGenerator:
            for portfolio, transactions in society.portfolio_transactions.items():
                yield Page(
                    name=portfolio,
                    value=f"**{len(transactions)}** transactions",
                )

        view = await PaginationView.create(
            interaction, page_generator(), title="Portfolios", description="List of portfolios.")
        await view.wait()
    
    @app_commands.command(name="list_archives",
                          description="List archives.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_archives(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        async def page_generator() -> PageGenerator:
            for archive, transactions in society.archive_transactions.items():
                portfolio_names = society.archive_portfolio_transactions.get(archive, {}).keys()
                yield Page(
                    name=archive,
                    value=f"**{len(transactions)}** transactions\n**Portfolios**: {', '.join(portfolio_names)}",
                )

        view = await PaginationView.create(
            interaction, page_generator(), title="Archives", description="List of archives.")
        await view.wait()
    
    @prepare_event.autocomplete("event_id")
    @run_event.autocomplete("event_id")
    @get_attendance_spreadsheet.autocomplete("event_id")
    @commit_event.autocomplete("event_id")
    @cull_event.autocomplete("event_id")
    @add_expense.autocomplete("event_id")
    @add_transaction.autocomplete("event_id")
    @list_transactions.autocomplete("event_id")
    @export_ie_spreadsheet.autocomplete("event_id")
    async def event_id_autocomplete(self, interaction: Interaction, current: str):
        if interaction.guild_id is None:
            return []
        history = recent_event_ids[interaction.guild_id]
        return [app_commands.Choice(name=event_name, value=event_id) for event_name, event_id in history
                if current in event_id or current.lower() in event_name.lower()]


async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
