from discord.ext import commands
from discord import (
    app_commands,
    Interaction,
    Attachment,
    EntityType,
    PrivacyLevel,
    File,
    ButtonStyle,
    NotFound,
    Embed,
    Color
)
from discord.ui import Button, View

from googleapiclient.errors import HttpError as GoogleHttpError

import logging

import qrcode
import io

from dateutil import parser
from datetime import datetime

from database import database, Permission, SocietyConfig, Transaction

from utils.embeds import success_embed, error_embed, inquiry_embed, fail_embed
from utils.google import (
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
from views import PaginationView, PageIterator, Page
from utils.receipts import process_receipt
from utils.society import export_income_and_expenditure_spreadsheet, bundle_receipts_to_zip
from modals.society import TransactionForm, EXPENSE_CATEGORY_LABELS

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
            default_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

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
            form_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        society.form_id_lookup[event_id] = form_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(
            embed=success_embed("Form link has been set."
                                f" You will need to run `/society prepare_event {event_id} replace:True`"))

    @app_commands.command(name="list_events",
                          description="List events or list events created from reoccuring event (if recurring_event_id is provided)",
                          extras={"permission": Permission.EVENT})
    @has_permission(Permission.EVENT)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
    async def list_events(self, interaction: Interaction, recurring_event_id: str | None = None):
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
                          description="Prepares event by setting up event for accounting"
                          " and creating discord event (if create_discord_event is True).",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str, create_discord_event: bool = False):
        await interaction.response.defer()
        
        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except RubricAPIError:
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        if event.event_start_time < datetime.now():
            await interaction.followup.send(embed=error_embed("Event has already started."))
            return

        if event.event_end_time < datetime.now():
            await interaction.followup.send(embed=error_embed("Event has already ended."))
            return
        
        # 5 year check
        if event.event_end_time.year - event.event_start_time.year > 5:
            await interaction.followup.send(embed=error_embed("Event cannot be more than 5 years long."))
            return

        assert interaction.guild is not None

        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(id=guild_id)
        if society.discord_event_id_lookup.get(event_id):
            old_discord_event = await interaction.guild.fetch_scheduled_event(society.discord_event_id_lookup[event_id])
            await old_discord_event.delete()
        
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

        society.prepare_event(event_id, discord_event_id)
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Event has been prepared."))

    @app_commands.command(name="run_event", description="Run event.",
                          extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: str, replace: bool = False):
        await interaction.response.defer()

        # create qr code,
        # create google form

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return
        
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.email, int(event_id))
        except RubricAPIError:
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        default_form_id = society.default_form_id

        try:
            if event_id in society.form_id_lookup and replace:
                await delete_file_from_drive(society.form_id_lookup[event_id])
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete old form id: {society.form_id_lookup[event_id]}")

        form_id: str
        if replace or event_id not in society.form_id_lookup:
            form_id = await create_default_google_form(
                event.event_name, default_form_id, society.form_editors)
        else:
            form_id = society.form_id_lookup[event_id]

        form_link = await generate_form_link(form_id)
        buf = io.BytesIO()

        qrcode.make(form_link).save(buf, format="PNG")
        buf.seek(0)
        qrcode_file = File(buf, filename="qrcode.png")

        society.form_id_lookup[event_id] = form_id
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)

        await interaction.followup.send(file=qrcode_file,
                    embed=success_embed(f"[Form Link]({form_link}) and QR code have been generated."))
    
    @app_commands.command(name="get_attendance_spreadsheet",
                          description="Retrieve attendance spreadsheet for given event ID.",
                          extras={"permission" : Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_attendance_spreadsheet(self, interaction: Interaction, event_id: str):
        await interaction.response.defer(ephemeral=True)
        
        society = await database.society.get_by_id(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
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
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def commit_event(self, interaction: Interaction, event_id: str, push_to_ledger: bool = True):
        await interaction.response.defer(ephemeral=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)

        if event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return

        attendance_spreadsheet = await retrieve_form_responses(society.form_id_lookup[event_id])
        transactions_spreadsheet = await export_income_and_expenditure_spreadsheet(
            society.event_transactions[event_id], society.financial_year)
        receipt_ids = society.receipts_lookup[event_id]
        receipt_files = [ await download_file_from_drive(file_id) for file_id in receipt_ids ]
        
        summary_embed = Embed(
            title="Event Summary",
            color=Color.blurple(),
            description="Transactions have " + ("**not** " if not push_to_ledger else "") + "been pushed to ledger."
        )
        
        spreadsheets = [
            File(attendance_spreadsheet, "Attendance Spreadsheet.xlsx"),
            File(transactions_spreadsheet, "Transactions Spreadsheet.xlsx"),
        ]
        
        if push_to_ledger:
            society.commit_events_to_ledger(event_id)
        
        await interaction.followup.send(
            embed=summary_embed,
            files=spreadsheets
        )
        
        for receipt_id, (receipt_file, file_name) in zip(receipt_ids, receipt_files):
            transaction = society.transactions.get(receipt_id)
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
                file=File(receipt_file, f"{receipt_id}_{file_name}")
            )
    
    @app_commands.command(name="cull_event",
                          description="Cull event. Removes all transactions not in ledger,"
                          " deletes all receipts, and removes form.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def cull_event(self, interaction: Interaction, event_id: str):
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        
        if event_id not in society.form_id_lookup:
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

        await database.society.cull_event(interaction.guild.id, event_id)

        for transaction_id in society.event_transactions[event_id]:
            transaction = society.transactions[transaction_id]
            if transaction.receipt_id is None:
                continue
            await delete_file_from_drive(transaction.receipt_id)

        await interaction.followup.send(embed=success_embed("Event has been cleaned up."))

    @app_commands.command(name="add_expense", description="Add expense.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_expense(self, interaction: Interaction,
                          receipt: Attachment,
                          category: str,
                          event_id: str | None = None,
                          portfolio: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)

        if receipt.content_type is None or not receipt.content_type.startswith("image"):
            await interaction.followup.send(embed=error_embed("Receipt must be an image."))
            return

        # NOTE: this will financial ledger, subcomm portfolio, and events

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id is not None and event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if portfolio is not None and portfolio not in society.portfolios:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
            return

        # for now assuming event
        receipt_bytes = await receipt.read()
        receipt_data = await process_receipt(receipt_bytes)

        description = ""
        for item in receipt_data["line_items"]:
            if description:
                description += ", "
            description += f"{item['item_name']} x {item['item_quantity']} (Cost: {item['item_price']})"

        transaction = Transaction(amount=receipt_data["total_amount"],
                                  gst_amount=receipt_data["gst_amount"],
                                  description=description,
                                  date=parser.parse(
            receipt_data["transaction_date"],
            dayfirst=True
        ),
            category=category,
            type="CR",
            portfolio=portfolio,
            event_id=event_id
            # NOTE: receipt id added later below
        )
        
        edit = True
        stop = False
        while edit:
            await interaction.followup.send(embed=success_embed("Transaction information:"
                                                                f"\nDescription: {transaction.description}"
                                                                f"\nAmount: {transaction.amount}"
                                                                f"\nDate: {transaction.date}"
                                                                f"\nCategory: {transaction.category}"
                                                                f"\nGST Amount: {transaction.gst_amount}"))
            
            # TODO: move this to own modal
            # im lazy
            
            confirm_button = Button(label="Confirm", style=ButtonStyle.green)
            edit_button = Button(label="Edit", style=ButtonStyle.blurple)
            cancel_button = Button(label="Cancel", style=ButtonStyle.red)
            view = View(timeout=600)
            view.add_item(confirm_button)
            view.add_item(edit_button)
            view.add_item(cancel_button)
            
            async def confirm_callback(interaction: Interaction):
                nonlocal edit
                edit = False
                await interaction.response.defer()
                view.stop()
            
            async def cancel_callback(interaction: Interaction):
                nonlocal edit, stop
                edit = False
                stop = True
                await interaction.response.defer()
                await interaction.followup.send(embed=fail_embed("Receipts not added"))
                view.stop()
            
            async def edit_callback(interaction: Interaction):
                nonlocal transaction
                form = TransactionForm(transaction=transaction)
                await interaction.response.send_modal(form)
                await form.wait()
                
                new_transaction = form.compile_transaction()
                if isinstance(new_transaction, str):
                    await interaction.followup.send(embed=error_embed(new_transaction))
                    return
                
                transaction = new_transaction
                view.stop()
            
            confirm_button.callback = confirm_callback
            edit_button.callback = edit_callback
            cancel_button.callback = cancel_callback

            await interaction.followup.send(embed=inquiry_embed("Please confirm receipt information."), view=view)
            await view.wait()
            if stop:
                return
        
        await interaction.followup.send(embed=success_embed("Adding receipts..."))

        file_id = await upload_file_to_drive(
            io.BytesIO(receipt_bytes),
            receipt.filename,
            receipt.content_type,
            "receipts"
        )
        await database.society.add_receipt_id_to_lookup(interaction.guild.id, event_id, file_id)
        transaction.receipt_id = file_id
        if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
            await interaction.followup.send(embed=error_embed(err))
            return

        await interaction.followup.send(embed=success_embed("Receipt has been added"))

    @app_commands.command(name="get_receipts", description="Get receipts.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(id="Event id or portfolio name to get receipts for.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def get_receipts(self, interaction: Interaction,
                           id: str):
        await interaction.response.defer()
        
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        
        if society.receipts_lookup.get(id) is None:
            await interaction.followup.send(embed=error_embed(f"Receipts not found for {id}"))
            return
        
        receipt_ids = society.receipts_lookup[id]
        
        # cant use gather, not thread safe
        receipt_files = [ await download_file_from_drive(file_id) for file_id in receipt_ids ]
        
        buffer = await bundle_receipts_to_zip(receipt_ids, receipt_files)
        
        await interaction.followup.send(file=File(buffer, "receipts.zip"),
                                embed=success_embed(f"Receipts for {id} have been retrieved."))

    @app_commands.command(name="add_transaction", description="Add transaction.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(transaction_type=[
        app_commands.Choice(name="Income", value="CR"),
        app_commands.Choice(name="Expense", value="DR")
    ])
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_transaction(self,
                              interaction: Interaction,
                              transaction_type: str,
                              event_id: str | None = None,
                              portfolio: str | None = None,
                              receipt_id: str | None = None):    
        transaction = Transaction(type=transaction_type,
                                  portfolio=portfolio,
                                  event_id=event_id,
                                  receipt_id=receipt_id
                                  )

        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        await form.wait()
        
        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction))
            return
        
        if err := await database.society.add_transaction(interaction.guild.id, transaction) is not None:
            await interaction.followup.send(embed=error_embed(err))
            return

        await interaction.followup.send(embed=success_embed("Transaction has been added"), ephemeral=True)

    @app_commands.command(name="list_transactions", description="List transactions.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction,
                                event_id: str | None = None,
                                portfolio: str | None = None,
                                archive: int | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if event_id is not None and event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return
        
        if portfolio is not None and portfolio not in society.portfolio_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
            return

        async def page_generator() -> PageIterator:
            transaction_ids = (society.event_transactions[event_id] if event_id is not None
                               else society.portfolio_transactions[portfolio] if portfolio is not None
                               else society.archive_transactions.get(archive, []) if archive is not None
                               else society.ledger_transactions
                               )

            for transaction_id in transaction_ids:
                transaction = society.transactions[transaction_id]
                yield Page(
                    name=f"{transaction.description} (ID: {transaction.id})",
                    value=f"Amount: {transaction.amount}\nDate: {transaction.date}\nCategory: {transaction.category}\nType: {transaction.type}")
        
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
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transaction(self, interaction: Interaction,
                               transaction_id: str,
                               category: str | None = None,
                               ):
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        if transaction_id not in society.transactions:
            await interaction.response.send_message(embed=error_embed("Transaction not found"))
            return
        transaction = society.transactions[transaction_id]
        
        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        await form.wait()
        
        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction))
            return
        
        if category is not None:
            transaction.category = category
                
        await database.society.patch_transaction(interaction.guild.id, transaction)
        await interaction.followup.send(embed=success_embed("Transaction has been edited."))

    @app_commands.command(name="delete_transaction", description="Delete transaction.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def delete_transaction(self, interaction: Interaction, transaction_id: str):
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
                          description="Export accounting P&L to a spreadsheet",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    async def export_ie_spreadsheet(self,
                                    interaction: Interaction,
                                    event_id: str | None = None,
                                    portfolio: str | None = None,
                                    archive: int | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)

        transactions: list[Transaction]
        if event_id is not None:
            if event_id not in society.event_transactions:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
                return

            transactions = [society.transactions[transaction_id]
                            for transaction_id in society.event_transactions[event_id]]
        elif portfolio is not None:
            if portfolio not in society.portfolio_transactions:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society create_portfolio {portfolio}` first"))
                return

            transactions = [society.transactions[transaction_id]
                            for transaction_id in society.portfolio_transactions[portfolio]]
        elif archive is not None:
            if archive not in society.archive_transactions:
                await interaction.followup.send(embed=error_embed(f"Archive for year {archive} not found"))
                return

            transactions = [society.transactions[transaction_id]
                            for transaction_id in society.archive_transactions[archive]]
        else:
            transactions = society.ledger_transactions

        buffer = await export_income_and_expenditure_spreadsheet(transactions, archive or society.financial_year)

        await interaction.followup.send(file=File(buffer, "transactions.xlsx"), embed=success_embed("Spreadsheet has been exported"))

    @app_commands.command(name="cull_transactions", description="Cull transactions for given archieved financial year.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def cull_transactions(self, interaction: Interaction, archive: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(id=interaction.guild.id)
        
        if archive not in society.archive_transactions:
            await interaction.followup.send(embed=error_embed(f"Archive for year {archive} not found"))
            return
        del society.archive_transactions[archive]
        
        await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        await interaction.followup.send(embed=success_embed(f"Transactions have been culled for archive year {archive}"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
