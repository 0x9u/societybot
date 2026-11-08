from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, Attachment, File, HTTPException, Embed, Color, Message

import io
import asyncio

from dateutil import parser
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

from database import database, Permission, SocietyConfig, Transaction
from database.society import sydney_today, GrantSubmission
import utils.society.report as charts
from utils.society.portal import grant_summary, now
from config import config

from utils.embeds import success_embed, error_embed, inquiry_embed
from utils.society.google import (
    GoogleHttpError,
    delete_file_from_drive,
    upload_file_to_drive,
    download_file_from_drive
)
from utils.permissions import has_permission
from views import PaginationView, PageGenerator, Page, TransactionConfirmView
from utils.society.receipts import process_receipt
from utils.society.rubric import fetch_event_tickets, paid_tickets_total, submit_form, upload_file, RubricAPIError
from utils.society.grants import (ASSET_GRANT_FORM_ID, ASSET_CATEGORIES, ASSET_AIMS_CATEGORIES, AssetEvidence,
                                  asset_grant_answers)
from utils.society.grant_submissions import (GRANT_LABELS, RUBRIC_ERRORS, refresh_grants,
                                             withdraw_grant as withdraw_submission)
from utils.society.society import (
    export_income_and_expenditure_spreadsheet,
    bundle_receipts_to_zip,
    PortfolioInput,
    PortfolioOptionalInput,
    event_id_autocomplete,
    calculate_owings,
    owing_line
)
from modals.society import (
    TransactionForm,
    EXPENSE_CATEGORY_LABELS,
    BulkEditForm,
    to_bulk_edit_text,
    parse_bulk_edit,
    MAX_TEXT_LENGTH
)

def ocr_money(text) -> Decimal:
    # the ocr model returns free text like "$45.90", a bad value is corrected in the edit modal
    try:
        return Decimal(str(text or "0").replace("$", "").replace(",", "").strip() or "0")
    except InvalidOperation:
        return Decimal("0")


def select_transaction_ids(society: SocietyConfig, event_id: str | None,
                           portfolio: str | None, archive: int | None) -> list[str] | str:
    if event_id is not None and event_id not in society.event_transactions:
        return f"You need to run `/society prepare_event {event_id}` first"

    if archive is None and portfolio is not None and portfolio not in society.portfolio_transactions:
        return f"You need to run `/transactions create_portfolio {portfolio}` first"

    return (society.event_transactions[event_id] if event_id is not None
            else society.archive_portfolio_transactions.get(str(archive), {}).get(portfolio, [])
                if portfolio is not None and archive is not None
            else society.portfolio_transactions[portfolio] if portfolio is not None
            else society.archive_transactions.get(str(archive), []) if archive is not None
            else society.ledger_transactions)

# TODO: command to set financial year :skull: (hardest and I cant be fucked)
class Transactions(commands.GroupCog, name="transactions", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.expense_menu = app_commands.ContextMenu(name="Add expense from receipt", callback=self.add_expense_menu)
        bot.tree.add_command(self.expense_menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.expense_menu.name, type=self.expense_menu.type)

    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def add_expense_menu(self, interaction: Interaction, message: Message):
        receipt = next((a for a in message.attachments if a.content_type and a.content_type.startswith("image")), None)
        if receipt is None:
            await interaction.response.send_message(embed=error_embed("That message has no receipt image."), ephemeral=True)
            return
        # category can be changed with Edit before confirming
        await self.process_expense(interaction, receipt, "Other", None, None, None)

    @app_commands.command(name="add_expense", description="Add expense. (ONLY SUPPORTS ONE RECEIPT PER TRANSACTION)",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.describe(receipt="Receipt to add.",
                           category="Category of expense.",
                           event_id="Event ID to add to.",
                           portfolio="Portfolio to add to (if event is provided, it will only be added when committed).",
                           person="Who paid out of pocket (expense: society owes them) or holds the money (income: they owe society).",
                           alcohol_amount="How much of the total was alcohol (Arc's activity grant asks for it)",
                           foreign_amount="Overseas purchase: the amount in its original currency, e.g. USD 20.00")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def add_expense(self, interaction: Interaction,
                        receipt: Attachment,
                        category: str,
                        event_id: str | None = None,
                        portfolio: PortfolioOptionalInput = None,
                        person: app_commands.Range[str, 1, 50] | None = None,
                        alcohol_amount: app_commands.Range[float, 0] | None = None,
                        foreign_amount: app_commands.Range[str, 1, 50] | None = None):
        await self.process_expense(interaction, receipt, category, event_id, portfolio, person,
                                   alcohol_amount, foreign_amount)

    @staticmethod
    async def process_expense(interaction: Interaction, receipt: Attachment, category: str, event_id: str | None,
                              portfolio: str | None, person: str | None,
                              alcohol_amount: float | None = None, foreign_amount: str | None = None) -> None:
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
            await interaction.followup.send(embed=error_embed(f"You need to run `/transactions create_portfolio {portfolio}` first"))
            return

        # for now assuming event
        receipt_bytes = await receipt.read()
        receipt_data = await process_receipt(receipt_bytes)
        if isinstance(receipt_data, list):
            await interaction.followup.send(embed=error_embed("We currently only support one receipt at a time."))
            return

        try:
            # pydantic rejects datetimes with a time component for date fields
            receipt_date = parser.parse(receipt_data.get("transaction_date"), dayfirst=True).date()  # pyright: ignore[reportArgumentType]  # missing date: TypeError, use today
        except (parser.ParserError, OverflowError, TypeError):
            receipt_date = sydney_today()

        description = ""
        for item in receipt_data.get("line_items") or []:
            if description:
                description += ", "
            description += f"{item.get('item_name', '?')} x {item.get('item_quantity', 1)} (Cost: {item.get('item_price', '?')})"

        transaction = Transaction(
            amount=ocr_money(receipt_data.get("total_amount")),
            gst_amount=ocr_money(receipt_data.get("gst_amount")),
            description=description or "No description",
            date=receipt_date,
            category=category,
            type="DR",
            portfolio=portfolio,
            event_id=event_id,
            person=person.strip() if person else None,
            alcohol_amount=alcohol_amount or 0,
            foreign_amount=foreign_amount.strip() if foreign_amount else None,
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
                f"\nGST Amount: {transaction.gst_amount}"
                + (f"\nAlcohol: {transaction.alcohol_amount}" if transaction.alcohol_amount else "")
                + (f"\nOverseas, originally {transaction.foreign_amount}" if transaction.foreign_amount else "")
                + (f"\n{owing_line(transaction.person, transaction.amount)}" if transaction.person else "")),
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

        if transaction.alcohol_amount > abs(transaction.amount):
            await interaction.followup.send(embed=error_embed(
                f"The alcohol part (${transaction.alcohol_amount}) can't be more than the total."), ephemeral=True)
            return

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

    @app_commands.command(name="sync_rubric_tickets",
                        description="Sync Rubric ticket sales into one income transaction, replacing the last sync.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(event_id="Event ID to sync ticket sales for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def sync_rubric_tickets(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric, society = await asyncio.gather(
            database.rubrics.get_by_id(interaction.guild.id),
            database.society.get_by_id(interaction.guild.id))
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        if society is None or event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        try:
            total, count = paid_tickets_total(await fetch_event_tickets(rubric.session_id, rubric.society_id, int(event_id)))
        except (RubricAPIError, KeyError, ValueError):
            await interaction.followup.send(embed=error_embed("Couldn't fetch tickets from Rubric for this event."))
            return

        description = f"Rubric ticket sales ({count} tickets)"
        old = society.transactions.get(society.rubric_ticket_transactions.get(event_id, ""))
        if old is not None:
            await database.society.update_transaction(
                interaction.guild.id, old.model_copy(update={"amount": total, "description": description}))
        elif count == 0:
            await interaction.followup.send(embed=error_embed("No paid tickets yet, nothing to sync."))
            return
        else:
            transaction = Transaction(type="CR", category="Sales", amount=total,
                                      description=description, event_id=event_id)
            if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
                await interaction.followup.send(embed=error_embed(err))
                return
            await database.society.set_rubric_ticket_transaction(interaction.guild.id, event_id, transaction.id)

        await interaction.followup.send(embed=success_embed(
            f"Synced {count} paid tickets: ${total:.2f} recorded as income for event {event_id}."))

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
        
        receipt_files = await asyncio.gather(*(download_file_from_drive(file_id) for file_id in receipt_ids))
        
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
                        portfolio="Portfolio to add to (if event is provided, it will only be added when committed).",
                        person="Who paid out of pocket (expense: society owes them) or holds the money (income: they owe society).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def add_transaction(self,
                            interaction: Interaction,
                            transaction_type: str,
                            event_id: str | None = None,
                            portfolio: PortfolioOptionalInput = None,
                            person: app_commands.Range[str, 1, 50] | None = None):
        assert interaction.guild is not None
        if transaction_type == "DR":
            # expenses need a receipt, only add_expense uploads one
            await interaction.response.send_message(embed=error_embed(
                "Expenses need a receipt, use `/transactions add_expense` instead."), ephemeral=True)
            return
        transaction = Transaction(type=cast(Literal["CR", "DR"], transaction_type),
                                portfolio=portfolio,
                                event_id=event_id,
                                person=person.strip() if person else None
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
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction,
                                event_id: str | None = None,
                                portfolio: PortfolioOptionalInput = None,
                                archive: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if isinstance(transaction_ids := select_transaction_ids(society, event_id, portfolio, archive), str):
            await interaction.followup.send(embed=error_embed(transaction_ids))
            return

        async def page_generator() -> PageGenerator:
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
                       if transaction.portfolio is not None and portfolio is None else "")
                    + (f"\n{owing_line(transaction.person, transaction.amount if transaction.type == 'DR' else -transaction.amount)}"
                       + (" (settled)" if transaction.settled else "")
                       if transaction.person else ""))
        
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
    @app_commands.describe(transaction_id="ID of transaction to edit.",
                           person="Who paid out of pocket (expense: society owes them) or holds the money (income: they owe society).",
                           clear_person="Remove the person from this transaction (Default: False).",
                           alcohol_amount="How much of the total was alcohol (0 for none)",
                           foreign_amount="Overseas purchase: the amount in its original currency, e.g. USD 20.00",
                           not_overseas="Mark this as not an overseas purchase (Default: False).")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transaction(self, interaction: Interaction,
                            transaction_id: str,
                            person: app_commands.Range[str, 1, 50] | None = None,
                            clear_person: bool = False,
                            alcohol_amount: app_commands.Range[float, 0] | None = None,
                            foreign_amount: app_commands.Range[str, 1, 50] | None = None,
                            not_overseas: bool = False
                            ):
        assert interaction.guild is not None
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if transaction_id not in society.transactions:
            await interaction.response.send_message(embed=error_embed("Transaction not found"), ephemeral=True)
            return
        transaction = society.transactions[transaction_id]
        if clear_person:
            transaction.person = None
        elif person:
            transaction.person = person.strip()
        if alcohol_amount is not None:
            transaction.alcohol_amount = Decimal(str(alcohol_amount)).quantize(Decimal("0.01"))
        if not_overseas:
            transaction.foreign_amount = None
        elif foreign_amount:
            transaction.foreign_amount = foreign_amount.strip()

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

        current = await database.society.get_by_id(interaction.guild.id)
        if current is not None and transaction_id in current.asset_grants:
            await interaction.followup.send(embed=error_embed(
                "This purchase has an Arc asset grant using its receipt. Run "
                f"`/transactions withdraw_asset_grant {transaction_id}` first (not possible once Arc approves it)."))
            return

        transaction = await database.society.delete_transaction(interaction.guild.id, transaction_id)
        if transaction is None:
            await interaction.followup.send(embed=error_embed("Transaction not found."))
            return

        if transaction.receipt_id is not None:
            await delete_file_from_drive(transaction.receipt_id)

        await interaction.followup.send(embed=success_embed("Transaction has been deleted."))

    @app_commands.command(name="asset_grant",
                          description="Apply for Arc's asset grant for a purchase (once per purchase).",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(transaction_id="The expense for the asset, its receipt goes to Arc",
                           category="Arc's asset grant stream",
                           description="Brief description of what was bought and why",
                           photo="Photo or design of the asset",
                           quantity="How many items were bought",
                           long_term_aims="Equipment, subscriptions, training: how it helps the club long term",
                           sale_price="Merchandise sold to members: price per item",
                           printed="Publications: printed (True) or online only (False)",
                           joint_with="Other clubs or programs that bought this with you",
                           notes="Anything else for Arc")
    @app_commands.choices(category=[app_commands.Choice(name=c, value=c) for c in ASSET_CATEGORIES])
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def asset_grant(self, interaction: Interaction, transaction_id: str, category: str,
                          description: app_commands.Range[str, 1, 500], photo: Attachment,
                          quantity: app_commands.Range[int, 1], long_term_aims: app_commands.Range[str, 1, 1000] | None = None,
                          sale_price: app_commands.Range[float, 0] | None = None, printed: bool = False,
                          joint_with: app_commands.Range[str, 1, 500] | None = None,
                          notes: app_commands.Range[str, 1, 1000] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        transaction = society.transactions.get(transaction_id)
        problem = ("Transaction not found." if transaction is None
                   else "Only expenses can get an asset grant." if transaction.type != "DR"
                   else "This expense has no receipt, Arc needs one." if transaction.receipt_id is None
                   else "Already applied, Arc gets one asset grant per purchase." if transaction_id in society.asset_grants
                   else f"Add `long_term_aims`, Arc asks for it on {category}." if category in ASSET_AIMS_CATEGORIES
                   and not long_term_aims
                   else "The photo has to be an image." if not (photo.content_type or "").startswith("image/")
                   else None)
        rubric = await database.rubrics.get_by_id(gid)
        verified = await database.verify.get_verified_user_by_id(gid, interaction.user.id)
        problem = problem or ("Please setup rubric first." if rubric is None else
                              "Verify yourself first (`/verify`), Arc needs the submitter's name and email."
                              if verified is None else None)
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        assert transaction is not None and transaction.receipt_id is not None and rubric and verified
        if not await database.society.claim_grant(gid, "asset_grants", transaction_id, interaction.user.id):
            await interaction.followup.send(embed=error_embed("Already applied, Arc gets one asset grant per purchase."))
            return

        try:
            receipt, receipt_name = await download_file_from_drive(transaction.receipt_id)
            photo_url, receipt_url = await asyncio.gather(upload_file(await photo.read(), photo.filename),
                                                          upload_file(receipt.getvalue(), receipt_name))
            uuid = await submit_form(rubric.session_id, rubric.society_id, ASSET_GRANT_FORM_ID, asset_grant_answers(
                AssetEvidence(description=description, category=category, contact_name=verified.name,
                              contact_email=verified.email, quantity=quantity, total=abs(transaction.amount),
                              gst=abs(transaction.gst_amount), photo=(photo.filename, photo_url),
                              receipt=(transaction.description, receipt_url), joint_with=joint_with,
                              long_term_aims=long_term_aims,
                              sale_price=Decimal(str(sale_price)) if sale_price is not None else None,
                              printed=printed, foreign_amount=transaction.foreign_amount, notes=notes)))
        except (*RUBRIC_ERRORS, GoogleHttpError) as e:
            await database.society.set_grant(gid, "asset_grants", transaction_id, None)
            await interaction.followup.send(embed=error_embed(f"Not submitted: {e}. Fix it and try again."))
            return
        await database.society.set_grant(gid, "asset_grants", transaction_id, GrantSubmission(
            uuid=uuid, status="submitted", submitted_at=now(), submitted_by=interaction.user.id))
        await interaction.followup.send(embed=success_embed(
            f"Asset grant submitted to Arc (`{uuid}`). Check on it with `/transactions asset_grants`."))

    @app_commands.command(name="asset_grants", description="Asset grants submitted to Arc and where they're at.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def asset_grants(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        grants = await refresh_grants(gid, "asset_grants", society.asset_grants, await database.rubrics.get_by_id(gid))

        async def pages() -> PageGenerator:
            for tid, grant in grants.items():
                t = society.transactions.get(tid)
                yield Page(name=f"{t.description[:80] if t else 'Deleted purchase'} `{tid}`",
                           value=f"{GRANT_LABELS[grant.status]}" + (f", ${abs(t.amount):.2f}" if t else "")
                                 + (f"\nGrant `{grant.uuid}`" if grant.uuid else ""))
        view = await PaginationView.create(interaction, pages(), title="Asset grants", ephemeral=True,
                                           no_results_msg="No asset grants yet, apply with `/transactions asset_grant`.")
        await view.wait()

    @app_commands.command(name="withdraw_asset_grant",
                          description="Withdraw a purchase's Arc asset grant, only while Arc hasn't approved it.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def withdraw_asset_grant(self, interaction: Interaction, transaction_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        problem = await withdraw_submission(gid, "asset_grants", transaction_id, society.asset_grants.get(transaction_id),
                                            await database.rubrics.get_by_id(gid))
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        await interaction.followup.send(embed=success_embed(
            "Asset grant withdrawn. Run `/transactions asset_grant` again to resubmit it."))

    @app_commands.command(name="list_owing",
                        description="Show who owes who across committed transactions.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(event_id="Only include this committed event's transactions.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def list_owing(self, interaction: Interaction, event_id: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if event_id is None:
            transaction_ids = society.ledger_transactions
        else:
            if event_id not in society.event_transactions:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
                return
            committed = set(society.ledger_transactions).union(*society.archive_transactions.values())
            transaction_ids = [t for t in society.event_transactions[event_id] if t in committed]
            if not transaction_ids:
                await interaction.followup.send(embed=error_embed(f"You need to run `/society commit_event {event_id}` first"))
                return

        owings = calculate_owings([society.transactions[t] for t in transaction_ids])
        if not owings:
            await interaction.followup.send(embed=success_embed("Nobody owes anything."))
            return

        async def page_generator() -> PageGenerator:
            for person, amount in sorted(owings.items(), key=lambda x: -abs(x[1])):
                yield Page(name=person, value=owing_line(person, amount))

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Owing for " + (f"event {event_id}" if event_id is not None else "annual ledger"))
        await view.wait()

    @app_commands.command(name="settle_owing",
                        description="Mark all of a person's transactions as settled (paid back).",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(person="Person who has been paid back or has paid the society.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def settle_owing(self, interaction: Interaction, person: app_commands.Range[str, 1, 50]):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        key = person.strip().casefold()
        transactions = [t for t in society.transactions.values()
                        if t.person is not None and t.person.casefold() == key and not t.settled]
        if not transactions:
            await interaction.followup.send(embed=error_embed(f"No unsettled transactions found for {person}."))
            return

        owings = calculate_owings(transactions)
        await database.society.settle_transactions(interaction.guild.id, [t.id for t in transactions])
        await interaction.followup.send(embed=success_embed(
            f"Settled {len(transactions)} transactions.\nBefore settling: "
            + "\n".join(owing_line(p, a) for p, a in owings.items())))

    @app_commands.command(name="bulk_edit",
                        description="Edit many transactions at once, like git rebase: uncomment the lines to edit.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(
        event_id="Event id to edit transactions for.",
        portfolio="Portfolio to edit transactions for.",
        archive="Year to edit transactions for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def bulk_edit(self, interaction: Interaction,
                        event_id: str | None = None,
                        portfolio: PortfolioOptionalInput = None,
                        archive: int | None = None):
        assert interaction.guild is not None
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if isinstance(transaction_ids := select_transaction_ids(society, event_id, portfolio, archive), str):
            await interaction.response.send_message(embed=error_embed(transaction_ids), ephemeral=True)
            return

        transactions = [society.transactions[t] for t in transaction_ids]
        text = to_bulk_edit_text(transactions)
        if not transactions or len(text) > MAX_TEXT_LENGTH:
            await interaction.response.send_message(embed=error_embed(
                "No transactions to edit." if not transactions else
                f"{len(transactions)} transactions are too many to fit, narrow it down with event_id, portfolio or archive."),
                ephemeral=True)
            return

        form = BulkEditForm(text)
        await interaction.response.send_modal(form)
        if await form.wait():
            return

        edited, errors = parse_bulk_edit(form.text.value, transactions)
        if errors:
            await interaction.followup.send(
                embed=error_embed("Nothing was saved, fix these lines and try again"
                                  " (your edits are attached):\n" + "\n".join(errors)[:3800]),
                file=File(io.BytesIO(form.text.value.encode()), "bulk_edit.txt"),
                ephemeral=True)
            return

        if not edited:
            await interaction.followup.send(embed=error_embed("No lines were uncommented, nothing changed."), ephemeral=True)
            return

        await database.society.update_transactions(interaction.guild.id, edited)
        await interaction.followup.send(embed=success_embed(f"{len(edited)} transactions have been edited."), ephemeral=True)


    @app_commands.command(name="export_ie_spreadsheet",
                        description="Export accounting P&L to a spreadsheet.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(event_id="Event id to export P&L for.",
                           portfolio="Portfolio to export P&L for.",
                           archive="Financial year to export P&L for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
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
                await interaction.followup.send(embed=error_embed(f"You need to run `/transactions create_portfolio {portfolio}` first"))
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

    @app_commands.command(name="export_audit",
                        description="Export a financial year's spreadsheet and all its receipts for an Arc audit.",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(archive="Archived financial year to export (Default: current financial year).")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def export_audit(self, interaction: Interaction, archive: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if archive is not None and str(archive) not in society.archive_transactions:
            await interaction.followup.send(embed=error_embed(f"Archive for year {archive} not found"))
            return

        transaction_ids = society.archive_transactions[str(archive)] if archive is not None else society.ledger_transactions
        transactions = [society.transactions[t] for t in transaction_ids]
        financial_year = archive or society.financial_year

        spreadsheet, receipt_files = await asyncio.gather(
            export_income_and_expenditure_spreadsheet(
                transactions, interaction.guild.name, society.financial_year_end, financial_year),
            asyncio.gather(*(download_file_from_drive(t.receipt_id) for t in transactions if t.receipt_id is not None)))
        files = [File(spreadsheet, f"audit-{financial_year}.xlsx")]

        if receipt_files:
            files.append(File(await bundle_receipts_to_zip(receipt_files), f"audit-{financial_year}-receipts.zip"))

        try:
            await interaction.followup.send(
                embed=success_embed(f"Audit export for financial year {financial_year}: "
                                    f"{len(transactions)} transactions, {len(receipt_files)} receipts."),
                files=files)
        except HTTPException as e:
            if e.status != 413:
                raise
            await interaction.followup.send(
                embed=error_embed("Export is too large to upload to Discord. Use `/transactions get_receipts` per event instead."))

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

    @app_commands.command(name="set_budget",
                          description="Set (or clear with 0) the budget for an expense category this financial year.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_budget(self, interaction: Interaction, category: str,
                         amount: app_commands.Range[float, 0, 99999999], year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        society = await database.society.get_by_id(interaction.guild.id)
        if society is None:
            society = SocietyConfig(_id=interaction.guild.id)
            await database.society.update_by_id(interaction.guild.id, society, upsert=True)
        value = Decimal(str(amount)).quantize(Decimal("0.01"))
        await database.society.set_budget(interaction.guild.id, year or society.financial_year, category,
                                          value if value > 0 else None)
        await interaction.followup.send(embed=success_embed(
            f"Budget for {category} set to ${value:.2f}." if value > 0 else f"Budget for {category} cleared."))

    @app_commands.command(name="budget",
                          description="Compare each category's budget with what's been spent (ledger + pending claims).",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def budget(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        year = year or society.financial_year
        ids = society.ledger_transactions if year == society.financial_year             else society.archive_transactions.get(str(year), [])
        rows = budget_rows(society, year, [society.transactions[t] for t in ids if t in society.transactions],
                           await database.claims.list(interaction.guild.id, ["REIMBURSEMENT_PENDING"]))
        if not rows:
            await interaction.followup.send(embed=error_embed(
                f"No budget or spending for {year}. Set one with `/transactions set_budget`."))
            return

        embed = Embed(title=f"Spending budget FY{year}", color=Color.blurple())
        for category, budgeted, spent, pending in rows:
            line = f"Spent ${spent:.2f}" + (f" (+${pending:.2f} pending claims)" if pending else "")
            if budgeted is not None:
                total = spent + pending
                pct = round(total / budgeted * 100) if budgeted else 0
                icon = "🔴" if total > budgeted else "🟠" if pct > 85 else "🟢"
                line = f"{icon} {line} of ${budgeted:.2f} ({pct}%), ${budgeted - total:.2f} left"
            embed.add_field(name=category, value=line, inline=False)
        budget_total = sum((b for _, b, _, _ in rows if b is not None), Decimal("0"))
        spent_total = sum((s + p for _, _, s, p in rows), Decimal("0"))
        embed.set_footer(text=f"Total: ${spent_total:.2f} of ${budget_total:.2f} budgeted")
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="report",
                          description="Treasurer report: income, expenses, budget and claims as charts and a spreadsheet.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def report(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(thinking=True)
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        year = year or society.financial_year
        ids = society.ledger_transactions if year == society.financial_year \
            else society.archive_transactions.get(str(year), [])
        transactions = [t for t in (society.transactions.get(i) for i in ids)
                        if t is not None and society.fy_label(t.date) == year]
        claims = [c for c in await database.claims.list(interaction.guild.id)
                  if society.fy_label(c.expense_date) == year]
        if not transactions and not claims:
            await interaction.followup.send(embed=error_embed(f"Nothing recorded for FY{year} yet."))
            return

        files, embed = await asyncio.to_thread(
            build_report, interaction.guild.name, year, transactions, claims,
            budget_rows(society, year, transactions, [c for c in claims if c.status == "REIMBURSEMENT_PENDING"]))
        await interaction.followup.send(embed=embed, files=files)


    @app_commands.command(name="grant_budget",
                          description="How much of this year's Arc grant allowance is used and what spending will need.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def grant_budget(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        summary = await grant_summary(interaction.guild.id, year)
        if isinstance(summary, str):
            await interaction.followup.send(embed=error_embed(summary))
            return
        colour = {"ok": Color.green(), "warn": Color.orange(), "over": Color.red()}[summary.level]
        status = {"ok": "✅ Within the allowance", "warn": "⚠️ Getting close to the allowance",
                  "over": "🚨 Over the allowance"}[summary.level]
        embed = Embed(title=f"Arc grant budget · {summary.tier.name} tier", color=colour,
                      description=f"{status}\n{summary.members} active members on Rubric · "
                                  f"limit **${summary.limit:,.0f}** a year")
        embed.add_field(name="Grants received", value=f"${summary.received:,.2f}\n(${summary.remaining:,.2f} left)")
        embed.add_field(name="Spending this year", value=f"${summary.expenses:,.2f}"
                        + (f"\n+${summary.pending_claims:,.2f} pending claims" if summary.pending_claims else ""))
        embed.add_field(name="Grants that spending needs", inline=False,
                        value=f"about **${summary.projected:,.2f}** ({summary.share:.0%} of expenses)"
                              + (f"\n~${summary.uncovered:,.2f} of it won't be covered by Arc" if summary.uncovered else ""))
        embed.set_footer(text=f"Counts every transaction this year, committed or not. Grants are recorded as "
                              f"'{config.arc.grant_category}' income. Limits and share are set in config.yml.")
        await interaction.followup.send(embed=embed)


def build_report(guild_name: str, year: int, transactions: list[Transaction], claims: list,
                 budget: list) -> tuple[list[File], Embed]:
    # charts are drawn off the event loop, matplotlib is slow-ish
    months = charts.monthly(transactions)
    income, expenses = charts.by_category(transactions, "CR"), charts.by_category(transactions, "DR")
    claim_rows = charts.claim_totals(claims)
    files: list[File] = []
    if months:
        files.append(File(charts.monthly_chart(months, f"{guild_name} · FY{year} income vs expenses"), "1-monthly.png"))
    if income:
        files.append(File(charts.category_chart(income, "Income by category", charts.INCOME), "2-income.png"))
    if expenses:
        files.append(File(charts.category_chart(expenses, "Expenses by category", charts.EXPENSE), "3-expenses.png"))
    if any(b is not None for _, b, _, _ in budget):
        files.append(File(charts.budget_chart(budget, "Budget vs spent"), "4-budget.png"))
    if claim_rows:
        files.append(File(charts.claims_chart(claim_rows, "Reimbursement claims"), "5-claims.png"))
    files.append(File(charts.report_sheet(months, income, expenses, budget, claim_rows), f"treasurer-report-FY{year}.xlsx"))

    total_in, total_out = sum(v for _, v in income), sum(v for _, v in expenses)
    embed = Embed(title=f"📊 Treasurer report · FY{year}", color=Color.blurple(),
                  description=f"**Income** ${total_in:,.2f}\n**Expenses** ${total_out:,.2f}\n"
                              f"**Net** {'+' if total_in >= total_out else '-'}${abs(total_in - total_out):,.2f}")
    if claim_rows:
        embed.add_field(name="Claims", value="\n".join(
            f"{charts.STATUS_LABEL[s]}: {n} (${a:,.2f})" for s, n, a in claim_rows), inline=False)
    if files and files[0].filename.endswith(".png"):
        embed.set_image(url=f"attachment://{files[0].filename}")
    embed.set_footer(text="Committed ledger only: commit events to include their transactions. Charts and spreadsheet attached.")
    return files, embed


def budget_rows(society: SocietyConfig, year: int, transactions: list[Transaction], pending_claims: list
                ) -> list[tuple[str, Decimal | None, Decimal, Decimal]]:
    """(category, budget, spent in ledger, pending claims) for every budgeted or spent category."""
    budgets = {k: Decimal(v) for k, v in society.budgets.get(str(year), {}).items()}
    spent: dict[str, Decimal] = {}
    for t in transactions:
        if t.type == "DR" and society.fy_label(t.date) == year:
            spent[t.category] = spent.get(t.category, Decimal("0")) + t.amount
    pending: dict[str, Decimal] = {}
    for c in pending_claims:
        if society.fy_label(c.expense_date) == year:
            pending[c.category] = pending.get(c.category, Decimal("0")) + c.amount
    categories = [c for c in EXPENSE_CATEGORY_LABELS if c in budgets or c in spent or c in pending]
    return [(c, budgets.get(c), spent.get(c, Decimal("0")), pending.get(c, Decimal("0"))) for c in categories]


async def setup(bot: commands.Bot):
    await bot.add_cog(Transactions(bot))
