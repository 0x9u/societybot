from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, Attachment, File, HTTPException, Embed, Color, Message

import io
import asyncio
import logging

from dateutil import parser
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import cast

from database import database, Permission, RubricConfig, SocietyConfig, Transaction
from database.society import portfolio_first, receipt_still_useful, sydney_today
import utils.society.report as charts

from utils.embeds import success_embed, error_embed, inquiry_embed
from utils.society.google import (
    delete_file_from_drive,
    GoogleHttpError,
    upload_file_to_drive,
    download_file_from_drive
)
from utils.permissions import has_permission, user_has_permission
from cogs.society.claims import file_claim, OPEN_CLAIMS
from views import PaginationView, PageGenerator, Page, TransactionConfirmView
from utils.society.receipts import compress_receipt, process_receipt, ReceiptOCRError, Receipt
from utils.society.rubric import fetch_event_tickets, paid_tickets_total, RubricAPIError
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
from cogs.society.rubric import _to_excel
from discord import Role
from discord.utils import MISSING
from utils.society.rubric import fetch_settlement_detail
from utils.society.rubric import fetch_settlements
from utils.society.portal import require_rubric
from modals.society.transaction_form import parse_date
from utils.society.society import EventIdInput, prepare_first, prepared_society
from utils.society.arc_ie import arc_ie_spreadsheet, arc_period
from utils.society.import_transactions import COLUMNS as IMPORT_COLUMNS, parse_transactions
from utils.society.portal import audit
from views.portal import ConfirmView
from openpyxl.utils.exceptions import InvalidFileException
import csv
import zipfile

FY_MOVE_ERROR = "The date can't move to another financial year, delete this and add it again."


def ocr_money(text) -> Decimal:
    # ocr model returns free text like "$45.90", bad values get fixed in the edit modal
    try:
        return Decimal(str(text or "0").replace("$", "").replace(",", "").strip() or "0")
    except InvalidOperation:
        return Decimal("0")


def select_transaction_ids(society: SocietyConfig, event_id: str | None,
                           portfolio: str | None, archive: int | None) -> list[str] | str:
    if event_id is not None and event_id not in society.event_transactions:
        return prepare_first(event_id)

    if event_id is None and archive is not None:
        if str(archive) not in society.archive_transactions:
            return f"Archive for year {archive} not found"
        if portfolio is not None and portfolio not in society.archive_portfolio_transactions.get(str(archive), {}):
            return f"{portfolio} archive for year {archive} not found"

    if archive is None and portfolio is not None and portfolio not in society.portfolio_transactions:
        return portfolio_first(portfolio)

    return (society.event_transactions[event_id] if event_id is not None
            else society.archive_portfolio_transactions[str(archive)][portfolio]
                if portfolio is not None and archive is not None
            else society.portfolio_transactions[portfolio] if portfolio is not None
            else society.archive_transactions[str(archive)] if archive is not None
            else society.ledger_transactions)

# TODO: command to set financial year (hardest and I cant be fucked)
async def sync_ticket_income(guild_id: int, society: SocietyConfig, rubric: RubricConfig,
                             event_id: str) -> tuple[Decimal, int, str | None]:
    """records rubric's paid tickets as one income transaction, replacing the last sync. returns (total, count, error)"""
    total, count = paid_tickets_total(await fetch_event_tickets(rubric.session_id, rubric.society_id, int(event_id)))
    description = f"Rubric ticket sales ({count} tickets)"
    previous = society.rubric_ticket_transactions.get(event_id)
    old = society.transactions.get(previous or "")
    if old is not None:
        await database.society.update_transactions(guild_id, [old.model_copy(update={"amount": total, "description": description})])
    elif count:
        transaction = Transaction(type="CR", category="Sales", amount=total, description=description, event_id=event_id)
        # claim first so two syncs at once cant both add the income
        if not await database.society.set_rubric_ticket_transaction(guild_id, event_id, transaction.id, previous):
            return total, count, None
        if (err := await database.society.add_transaction(guild_id, transaction, allow_stale=True)) is not None:
            await database.society.unset_rubric_ticket_transaction(guild_id, event_id)
            return total, count, err
    return total, count, None


class Transactions(commands.GroupCog, name="transactions", group_extras={"category": SOCIETY}):
    portfolio_group = app_commands.Group(name="portfolio", description="Portfolios")
    budget_group = app_commands.Group(name="budget", description="Budgets and reports")
    owing_group = app_commands.Group(name="owing", description="Who owes who")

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
        # category can be changed w/ Edit before confirming
        await self.process_expense(interaction, receipt, "Other", None, None)

    @app_commands.command(name="add_expense", description="Add an expense (one receipt per transaction).")
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.describe(claim="Get paid back for money you spent (only needs CLAIMS, non-execs need it accepted)",
                           receipt="Receipt to add.",
                           category="Category of expense.",
                           event_id="Event ID to add to.",
                           portfolio="Portfolio to add to (with an event, it's added once the event is committed).",
                           alcohol_amount="How much of the total was alcohol (Arc's activity grant asks for it)",
                           foreign_amount="Overseas purchase: the amount in its original currency, e.g. USD 20.00")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    async def add_expense(self, interaction: Interaction,
                        receipt: Attachment,
                        category: str,
                        event_id: EventIdInput | None = None,
                        portfolio: PortfolioOptionalInput = None,
                        alcohol_amount: app_commands.Range[float, 0] | None = None,
                        foreign_amount: app_commands.Range[str, 1, 50] | None = None,
                        claim: bool = False):
        # checked here cuz the perm depends on the claim option
        if not (await user_has_permission(interaction, Permission.ACCOUNTING)
                or (claim and await user_has_permission(interaction, Permission.CLAIMS))):
            await interaction.response.send_message(embed=error_embed(
                "You need a role with the CLAIMS permission and `claim` set, or the ACCOUNTING permission."),
                ephemeral=True)
            return
        await self.process_expense(interaction, receipt, category, event_id, portfolio,
                                   alcohol_amount, foreign_amount, claim)

    @staticmethod
    async def process_expense(interaction: Interaction, receipt: Attachment, category: str, event_id: str | None,
                              portfolio: str | None,
                              alcohol_amount: float | None = None, foreign_amount: str | None = None,
                              claim: bool = False) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        is_pdf = claim and (receipt.content_type or "").startswith("application/pdf")
        if not is_pdf and not (receipt.content_type or "").startswith("image"):
            await interaction.followup.send(embed=error_embed(
                "Receipt must be an image or PDF." if claim else "Receipt must be an image."))
            return
        # NOTE: pil cant read heic so it cant become a jpeg, and arc wont take it for grants
        if (receipt.content_type or "").startswith(("image/heic", "image/heif")):
            await interaction.followup.send(embed=error_embed(
                "HEIC photos cant be used, send it as a JPG or PNG (iPhone: Settings > Camera > Formats > Most Compatible)."))
            return

        bank = await database.bank_accounts.get_by_id(interaction.user.id) if claim else None
        if claim and (bank is None or not bank.account_number):
            await interaction.followup.send(embed=error_embed("Save your bank details first with `/member set_bank`."))
            return

        # NOTE: this will financial ledger, subcomm portfolio, and events

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if isinstance(err := select_transaction_ids(society, event_id, portfolio, None), str):
            await interaction.followup.send(embed=error_embed(err))
            return

        # for now assuming event
        receipt_bytes = await receipt.read()
        try:
            if is_pdf:  # OCR only reads images
                raise ReceiptOCRError("PDF receipt")
            receipt_data = await process_receipt(receipt_bytes)
        except ReceiptOCRError:
            logging.exception("Receipt OCR failed")
            await interaction.followup.send(embed=error_embed(
                "Couldn't read the receipt automatically, press **Edit** to enter the details manually."),
                ephemeral=True)
            receipt_data = cast(Receipt, {})  # blank fields fall back to today / $0 below
        if isinstance(receipt_data, list):
            await interaction.followup.send(embed=error_embed("We currently only support one receipt at a time."))
            return

        try:
            # pydantic rejects datetimes w/ a time component for date fields
            receipt_date = parse_date(receipt_data.get("transaction_date"))  # pyright: ignore[reportArgumentType]  # missing date: TypeError, use today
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
            description=description[:4000] or "No description",  # edit modal's limit
            date=receipt_date,
            category=category,
            type="DR",
            portfolio=portfolio,
            event_id=event_id,
            alcohol_amount=Decimal(str(alcohol_amount or 0)),
            foreign_amount=foreign_amount.strip() if foreign_amount else None,
            # NOTE: receipt id added later below
        )
        
        user_id = interaction.user.id
        while True:
            await interaction.followup.send(
                embed=success_embed("**Transaction information:**"
                f"\nDescription: {transaction.description[:3500]}"  # embed limit is 4096 w/ the lines below
                f"\nAmount: {transaction.amount}"
                f"\nDate: {transaction.date.strftime('%d/%m/%Y')}"
                f"\nCategory: {transaction.category}"
                f"\nGST Amount: {transaction.gst_amount}"
                + (f"\nAlcohol: {transaction.alcohol_amount}" if transaction.alcohol_amount else "")
                + (f"\nOverseas, originally {transaction.foreign_amount}" if transaction.foreign_amount else "")),
                ephemeral=True)

            view = TransactionConfirmView(user_id, transaction,
                                          supplier=(receipt_data.get("merchant_name") or "") if claim else None)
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

        if claim:
            assert bank is not None and view.supplier is not None
            await file_claim(interaction, transaction, view.supplier, bank, receipt_bytes, receipt)
            return

        await interaction.followup.send(embed=success_embed("Adding receipts..."), ephemeral=True)

        # outside an event a receipt is only for the asset grant, which closes 30 days after purchase
        keep_receipt = transaction.event_id is not None or receipt_still_useful(transaction.date)
        file_id = None
        if keep_receipt:
            data, name, mimetype = await compress_receipt(receipt_bytes, receipt.filename,
                                                          receipt.content_type or "application/octet-stream")
            file_id = await upload_file_to_drive(io.BytesIO(data), name, mimetype, "receipts")

        transaction.receipt_id = file_id
        if (err := await database.society.add_transaction(interaction.guild.id, transaction,
                                                          needs_receipt=keep_receipt)) is not None:
            await interaction.followup.send(embed=error_embed(err), ephemeral=True)
            if file_id is not None:
                await delete_file_from_drive(file_id)
            return

        hint = ("" if transaction.event_id is not None
                else "\nBought an asset? Apply for Arc's asset grant with `/grant asset`." if keep_receipt
                else "\nThe receipt wasn't kept: it's over 30 days old, so Arc won't take an asset grant for it.")
        await interaction.followup.send(embed=success_embed(
            f"Receipt has been added\nTransaction ID: `{transaction.id}`{hint}"), ephemeral=True)

    @app_commands.command(name="sync_rubric_tickets",
                        description="Sync Rubric ticket sales into one income transaction, replacing the last sync.")
    @app_commands.describe(event_id="Event ID to sync ticket sales for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def sync_rubric_tickets(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if (rubric := await require_rubric(interaction)) is None:
            return

        if (society := await prepared_society(interaction, event_id)) is None:
            return

        try:
            total, count, err = await sync_ticket_income(interaction.guild.id, society, rubric, event_id)
        except (RubricAPIError, KeyError, ValueError):
            await interaction.followup.send(embed=error_embed("Couldn't fetch tickets from Rubric for this event."))
            return

        if err is not None:
            await interaction.followup.send(embed=error_embed(err))
            return
        if count == 0 and event_id not in society.rubric_ticket_transactions:
            await interaction.followup.send(embed=error_embed("No paid tickets yet, nothing to sync."))
            return

        await interaction.followup.send(embed=success_embed(
            f"Synced {count} paid tickets: ${total:.2f} recorded as income for event {event_id}."))

    @app_commands.command(name="add_income", description="Add income.")
    @app_commands.describe(
                        event_id="Event ID to add to.",
                        portfolio="Portfolio to add to (with an event, it's added once the event is committed).",
                        person="Who holds the money (they owe the society).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def add_income(self,
                            interaction: Interaction,
                            event_id: EventIdInput | None = None,
                            portfolio: PortfolioOptionalInput = None,
                            person: app_commands.Range[str, 1, 50] | None = None):
        assert interaction.guild is not None
        transaction = Transaction(type="CR",
                                portfolio=portfolio,
                                event_id=event_id,
                                person=person.strip() if person else None
                                )

        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        if await form.wait():
            return

        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction), ephemeral=True)
            return

        if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
            await interaction.followup.send(embed=error_embed(err), ephemeral=True)
            return

        await interaction.followup.send(embed=success_embed("Transaction has been added"), ephemeral=True)

    @app_commands.command(
        name="list_transactions",
        description="List transactions. With several filters, the first one in the list is used.")
    @app_commands.describe(
        event_id="Event id to list transactions for.",
        portfolio="Portfolio to list transactions for.",
        archive="Year to list transactions for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def list_transactions(self, interaction: Interaction,
                                event_id: EventIdInput | None = None,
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
                    f"Description: {transaction.description[:400]}"  # 10 rows a page, discord caps an embed at 6000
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

    @app_commands.command(name="edit", description="Edit transaction.")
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
        original_fy = society.fy_label(transaction.date)
        if clear_person:
            transaction.person = None
        elif person:
            transaction.person = person.strip()
        if alcohol_amount is not None:
            transaction.alcohol_amount = Decimal(str(alcohol_amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not_overseas:
            transaction.foreign_amount = None
        elif foreign_amount:
            transaction.foreign_amount = foreign_amount.strip()

        form = TransactionForm(transaction=transaction)
        await interaction.response.send_modal(form)
        if await form.wait():
            return

        if isinstance(transaction := form.compile_transaction(), str):
            await interaction.followup.send(embed=error_embed(transaction), ephemeral=True)
            return

        if society.fy_label(transaction.date) != original_fy:
            await interaction.followup.send(embed=error_embed(FY_MOVE_ERROR), ephemeral=True)
            return

        if not await database.society.update_transactions(interaction.guild.id, [transaction]):
            await interaction.followup.send(embed=error_embed("Transaction was deleted while you were editing it."), ephemeral=True)
            return
        await interaction.followup.send(embed=success_embed("Transaction has been edited."), ephemeral=True)

    @app_commands.command(name="delete", description="Delete transaction.")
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
                f"`/grant withdraw_asset {transaction_id}` first (not possible once Arc approves it)."))
            return

        existing = current.transactions.get(transaction_id) if current is not None else None
        if current is not None and existing is not None and current.fy_label(existing.date) != current.financial_year:
            await interaction.followup.send(embed=error_embed("Only this financial year's transactions can be deleted."))
            return

        transaction = await database.society.delete_transaction(interaction.guild.id, transaction_id)
        if transaction is None:
            await interaction.followup.send(embed=error_embed("Transaction not found."))
            return

        if transaction.receipt_id is not None:
            try:
                await delete_file_from_drive(transaction.receipt_id)
            except GoogleHttpError:  # transaction already gone, a stray file shouldnt look like a failure
                logging.warning(f"Unable to delete file id: {transaction.receipt_id}")

        await interaction.followup.send(embed=success_embed("Transaction has been deleted."))

    @app_commands.command(name="bulk_edit",
                        description="Edit many transactions at once, like git rebase: uncomment the lines to edit.")
    @app_commands.describe(
        event_id="Event id to edit transactions for.",
        portfolio="Portfolio to edit transactions for.",
        archive="Year to edit transactions for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def bulk_edit(self, interaction: Interaction,
                        event_id: EventIdInput | None = None,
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

        before = {t.id: t for t in transactions}
        if any(society.fy_label(t.date) != society.fy_label(before[t.id].date) for t in edited):
            await interaction.followup.send(embed=error_embed(FY_MOVE_ERROR + " Nothing was saved."), ephemeral=True)
            return

        if not await database.society.update_transactions(interaction.guild.id, edited):
            await interaction.followup.send(embed=error_embed(
                "A transaction was deleted while you were editing, nothing was saved."), ephemeral=True)
            return
        await interaction.followup.send(embed=success_embed(f"{len(edited)} transactions have been edited."), ephemeral=True)

    @app_commands.command(name="import", description="Import this financial year's transactions from a CSV or XLSX.")
    @app_commands.describe(file=f"Headers: {', '.join(IMPORT_COLUMNS)}")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def import_transactions(self, interaction: Interaction, file: Attachment):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_id = interaction.guild.id

        if not file.filename.lower().endswith((".csv", ".xlsx")) or file.size > 2_000_000:
            await interaction.followup.send(embed=error_embed("Attach a .csv or .xlsx file under 2MB."))
            return
        try:
            rows, errors = await asyncio.to_thread(parse_transactions, file.filename, await file.read())
        except (UnicodeDecodeError, csv.Error, zipfile.BadZipFile, InvalidFileException, OSError):
            await interaction.followup.send(embed=error_embed("Couldn't read that file, save it as .csv (UTF-8) or .xlsx."))
            return

        society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)
        current_fy, today = society.fy_label(sydney_today()), sydney_today()
        for number, t in rows:
            if t.date > today or society.fy_label(t.date) != current_fy:
                errors.append(f"Row {number}: {t.date:%d/%m/%Y} isn't in the current financial year ({current_fy}) up to today")
            if t.event_id is not None and t.event_id not in society.receipts_lookup:
                errors.append(f"Row {number}: run `/event prepare {t.event_id}` first")
            if t.portfolio is not None and t.portfolio not in society.portfolio_transactions:
                errors.append(f"Row {number}: {portfolio_first(t.portfolio)}")
        if errors:
            shown = "\n".join(sorted(errors, key=lambda e: int(e.split(":")[0].removeprefix("Row ")) if e.startswith("Row ") else 0)[:15])
            more = f"\n...and {len(errors) - 15} more" if len(errors) > 15 else ""
            await interaction.followup.send(embed=error_embed(f"Nothing was imported, fix these and try again:\n{shown}{more}"))
            return
        if not rows:
            await interaction.followup.send(embed=error_embed(f"No rows found. The first row must be the headers: {', '.join(IMPORT_COLUMNS)}"))
            return

        transactions = [t for _, t in rows]
        spent = sum(t.amount for t in transactions if t.type == "DR")
        earned = sum(t.amount for t in transactions if t.type == "CR")
        events = sorted({t.event_id for t in transactions if t.event_id})
        view = ConfirmView(interaction.user.id, f"Import {len(transactions)}")
        await interaction.followup.send(embed=Embed(
            title=f"Import {len(transactions)} transactions?", color=Color.blurple(),
            description=f"Expenses: ${spent:.2f}\nIncome: ${earned:.2f}"
                        + (f"\nEvents: {', '.join(events)}" if events else "")
                        + "\nImported expenses have no receipt attached."), view=view)
        await view.wait()
        if not view.confirmed:
            return

        failed = []
        for number, t in rows:
            if (err := await database.society.add_transaction(guild_id, t, needs_receipt=False)) is not None:
                failed.append(f"Row {number}: {err}")
        await audit(guild_id, interaction.user.id, "CREATE", "transactions", file.filename,
                    f"imported {len(rows) - len(failed)} of {len(rows)}")
        if failed:
            await interaction.followup.send(embed=error_embed(
                f"Imported {len(rows) - len(failed)} of {len(rows)}, these failed:\n" + "\n".join(failed[:15])))
            return
        await interaction.followup.send(embed=success_embed(f"Imported {len(rows)} transactions."))

    @app_commands.command(name="export_ie_spreadsheet",
                        description="Export accounting P&L to a spreadsheet.")
    @app_commands.describe(event_id="Event id to export P&L for.",
                           portfolio="Portfolio to export P&L for.",
                           archive="Financial year to export P&L for.",
                           receipts="Also attach a zip of the receipts (Default: False).",
                           arc_format="Arc's re-affiliation ledger: Term 3 last year to the end of Term 2 (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def export_ie_spreadsheet(self,
                                    interaction: Interaction,
                                    event_id: EventIdInput | None = None,
                                    portfolio: PortfolioOptionalInput = None,
                                    archive: int | None = None,
                                    receipts: bool = False,
                                    arc_format: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        if arc_format:
            if event_id is not None or portfolio is not None:
                await interaction.followup.send(embed=error_embed("Arc's ledger is for the whole society, leave out the event and portfolio."))
                return

        if isinstance(transaction_ids := select_transaction_ids(society, event_id, portfolio, archive), str):
            await interaction.followup.send(embed=error_embed(transaction_ids))
            return
        transactions = [society.transactions[t] for t in transaction_ids]
        
        name : str
        if event_id is not None:
            name = f"{interaction.guild.name} (Event {event_id})"
        elif portfolio is not None:
            name = f"{interaction.guild.name} {portfolio.capitalize()} Portfolio"
        else:
            name = interaction.guild.name

        if arc_format:
            year = archive or society.financial_year
            # term 3 last year to end of term 2, so last year's term 3 comes out of its archive
            start, end = arc_period(year)
            transactions = [t for tid, t in society.transactions.items() if society.in_books(tid) and start <= t.date < end]
            files = [File(await arc_ie_spreadsheet(transactions, year), f"Income & Expenditure {year}.xlsx")]
        else:
            files = [File(await export_income_and_expenditure_spreadsheet(
                transactions, name, society.financial_year_end, archive or society.financial_year), "transactions.xlsx")]
        if receipts and (receipt_files := await asyncio.gather(
                *(download_file_from_drive(t.receipt_id) for t in transactions if t.receipt_id is not None))):
            files.append(File(await bundle_receipts_to_zip(receipt_files), "receipts.zip"))

        try:
            await interaction.followup.send(files=files, embed=success_embed("Spreadsheet has been exported"))
        except HTTPException as e:
            if e.status != 413:
                raise
            await interaction.followup.send(embed=error_embed(
                "Export is too large to upload to Discord. Try one event or portfolio at a time."))

    @app_commands.command(name="cull", description="Delete an archived financial year's transactions.")
    @app_commands.describe(archive="Financial year to cull transactions for.",
                           portfolio="Portfolio to cull transactions for.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def cull_transactions(self, interaction: Interaction, archive: int, portfolio: PortfolioOptionalInput = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        target = f"archive year {archive}" + (f" and portfolio {portfolio}" if portfolio is not None else "")
        question = (f"Are you sure you want to delete every transaction for {target}?" if portfolio is None else
                    f"Are you sure you want to remove portfolio {portfolio} from archive year {archive}? "
                    "Its transactions stay in the archive.")
        view = ConfirmView(interaction.user.id, "Cull")
        await interaction.followup.send(embed=error_embed(f"{question} This can't be undone."), view=view)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=success_embed("Cull cancelled, nothing was deleted."))
            return

        receipt_ids = await database.society.cull_archived_transactions(interaction.guild.id, archive, portfolio)
        if receipt_ids is None:
            await interaction.followup.send(
                embed=error_embed(f"Archive for year {archive}"
                                  + ( f" and portfolio {portfolio}" if portfolio is not None else "")
                                  + " could not be found"))
            return
        for receipt_id in receipt_ids:
            try:
                await delete_file_from_drive(receipt_id)
            except GoogleHttpError:  # transactions already gone, a stray file shouldnt look like a failure
                logging.warning(f"Unable to delete file id: {receipt_id}")

        await interaction.followup.send(embed=success_embed(
            f"Transactions have been culled for {target}" if portfolio is None
            else f"Portfolio {portfolio} removed from archive year {archive}, its transactions were kept"))
    
    @app_commands.command(name="list_archives",
                          description="List archives.")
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

    @portfolio_group.command(name="set_role",
                          description="Set the role pinged for a portfolio's content deadlines (empty to clear).")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_portfolio_role(self, interaction: Interaction, portfolio: PortfolioInput, role: Role | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        society = await database.society.get_by_id(interaction.guild.id)
        if society is None or portfolio not in society.portfolio_transactions:
            await interaction.followup.send(embed=error_embed(portfolio_first(portfolio)))
            return
        await database.society.set_portfolio_role(interaction.guild.id, portfolio, role.id if role else None)
        await interaction.followup.send(embed=success_embed(
            f"{portfolio} deadlines now ping {role.mention}." if role else f"Cleared the role for {portfolio}."))

    @app_commands.command(name="list_settlements", description="List Rubric settlements (payouts to the society).")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def list_settlements(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            settlements = (await fetch_settlements(rubric.session_id, rubric.society_id)).get("allSettlements", [])
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        total = sum((ocr_money(s.get("finalamount")) for s in settlements), Decimal("0"))

        async def pages() -> PageGenerator:
            for s in settlements:
                yield Page(name=f"{s.get('settlementtype', 'Settlement')} {s.get('finalamount', '')} (ID {s.get('settlementid')})",
                           value=f"{s.get('settlementdesc', '')}\n{s.get('created', '')}, ref {s.get('reference', '-')}")
        view = await PaginationView.create(interaction, pages(), title="Settlements",
                                           description=f"Total ${total:,.2f}", ephemeral=True)
        await view.wait()

    @app_commands.command(name="settlement", description="Download one settlement's breakdown.")
    @has_permission(Permission.RUBRIC)
    @app_commands.guild_only()
    async def settlement(self, interaction: Interaction, settlement_id: app_commands.Range[int, 1]):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            data = await fetch_settlement_detail(rubric.session_id, rubric.society_id, settlement_id)
        except RubricAPIError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        rows = data.get("allSettlements", [])
        await interaction.followup.send(
            embed=success_embed(f"**{data.get('settlementtype', 'Settlement')} {data.get('finalamount', '')}**"
                                f" for {data.get('societyname', '')}, {len(rows)} lines."),
            file=File(await asyncio.to_thread(_to_excel, rows), f"Settlement {settlement_id}.xlsx") if rows else MISSING)

    @portfolio_group.command(name="create",
                          description="Create portfolio.")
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

    @portfolio_group.command(name="delete",
                          description="Delete portfolio.")
    @app_commands.describe(portfolio="Name of portfolio to delete.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def delete_portfolio(self, interaction: Interaction, portfolio: PortfolioInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        # paid claim is recorded against its portfolio, deleting it would make these unpayable
        open_claims = [c for c in await database.claims.list(interaction.guild.id, OPEN_CLAIMS) if c.portfolio == portfolio]
        if open_claims:
            await interaction.followup.send(embed=error_embed(
                "Pay, reject or delete these claims first:\n" + "\n".join(f"- `{c.id}`, ${c.amount:.2f}" for c in open_claims)[:3900]))
            return

        if isinstance(err := await database.society.delete_portfolio(interaction.guild.id, portfolio), str):
            await interaction.followup.send(
                embed=error_embed(err))
            return
        
        await interaction.followup.send(
            embed=success_embed(f"Portfolio {portfolio} has been deleted"))

    @portfolio_group.command(name="list",
                          description="List portfolios.")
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

    @budget_group.command(name="set",
                          description="Set (or clear with 0) the budget for an expense category this financial year.")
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
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        # NOTE: financial_year only rolls on a ledger write, so in january it can still be last year
        await database.society.set_budget(interaction.guild.id, year or society.fy_label(sydney_today()), category,
                                          value if value > 0 else None)
        await interaction.followup.send(embed=success_embed(
            f"Budget for {category} set to ${value:.2f}." if value > 0 else f"Budget for {category} cleared."))

    @budget_group.command(name="view",
                          description="Compare each category's budget with what's been spent (ledger + pending claims).")
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def budget(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        year = year or society.fy_label(sydney_today())
        ids = society.ledger_transactions if year == society.financial_year             else society.archive_transactions.get(str(year), [])
        rows = budget_rows(society, year, [society.transactions[t] for t in ids if t in society.transactions],
                           await database.claims.list(interaction.guild.id, ["REIMBURSEMENT_PENDING"]))
        if not rows:
            await interaction.followup.send(embed=error_embed(
                f"No budget or spending for {year}. Set one with `/transactions budget set`."))
            return

        embed = Embed(title=f"Spending budget FY{year}", color=Color.blurple())
        for category, budgeted, spent, pending in rows:
            line = f"Spent ${spent:.2f}" + (f" (+${pending:.2f} pending claims)" if pending else "")
            if budgeted is not None:
                total = spent + pending
                pct = round(total / budgeted * 100) if budgeted else 0
                icon = "Over:" if total > budgeted else "Close:" if pct > 85 else "OK:"
                line = f"{icon} {line} of ${budgeted:.2f} ({pct}%), ${budgeted - total:.2f} left"
            embed.add_field(name=category, value=line, inline=False)
        budget_total = sum((b for _, b, _, _ in rows if b is not None), Decimal("0"))
        spent_total = sum((s + p for _, _, s, p in rows), Decimal("0"))
        embed.set_footer(text=f"Total: ${spent_total:.2f} of ${budget_total:.2f} budgeted")
        await interaction.followup.send(embed=embed)

    @budget_group.command(name="report",
                          description="Treasurer report: income, expenses, budget and claims as charts and a spreadsheet.")
    @app_commands.describe(year="Financial year (Default: current)")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def report(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(thinking=True)
        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        year = year or society.fy_label(sydney_today())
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

    @owing_group.command(name="list",
                        description="Show who owes who across committed transactions.")
    @app_commands.describe(event_id="Only include this committed event's transactions.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def list_owing(self, interaction: Interaction, event_id: EventIdInput | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if event_id is None:
            transaction_ids = society.ledger_transactions
        else:
            if event_id not in society.event_transactions:
                await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
                return
            committed = set(society.ledger_transactions).union(*society.archive_transactions.values())
            transaction_ids = [t for t in society.event_transactions[event_id] if t in committed]
            if not transaction_ids:
                await interaction.followup.send(embed=error_embed(f"You need to run `/event commit {event_id}` first"))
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

    @owing_group.command(name="settle",
                        description="Mark all of a person's transactions as settled (paid back).")
    @app_commands.describe(person="Person who has been paid back or has paid the society.")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def settle_owing(self, interaction: Interaction, person: app_commands.Range[str, 1, 50]):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        key = person.strip().casefold()
        # same set owing list counts, uncommitted event transactions arent owed yet
        committed = set(society.ledger_transactions).union(*society.archive_transactions.values())
        transactions = [t for tid, t in society.transactions.items() if tid in committed
                        and t.person is not None and t.person.casefold() == key and not t.settled]
        if not transactions:
            await interaction.followup.send(embed=error_embed(f"No unsettled transactions found for {person}."))
            return

        owings = calculate_owings(transactions)
        await database.society.settle_transactions(interaction.guild.id, [t.id for t in transactions])
        await interaction.followup.send(embed=success_embed(
            f"Settled {len(transactions)} transactions.\nBefore settling: "
            + "\n".join(owing_line(p, a) for p, a in owings.items())))


def build_report(guild_name: str, year: int, transactions: list[Transaction], claims: list,
                 budget: list) -> tuple[list[File], Embed]:
    # charts drawn off the event loop, matplotlib is slowish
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
    embed = Embed(title=f"Treasurer report · FY{year}", color=Color.blurple(),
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
