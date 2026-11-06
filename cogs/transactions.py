from discord.ext import commands
from discord import app_commands, Interaction, Attachment, File, HTTPException

import io
import asyncio

from dateutil import parser
from datetime import date
from decimal import Decimal
from typing import Literal, cast

from database import database, Permission, SocietyConfig, Transaction

from utils.embeds import success_embed, error_embed, inquiry_embed
from utils.google import (
    delete_file_from_drive,
    upload_file_to_drive,
    download_file_from_drive
)
from utils.permissions import has_permission
from views import PaginationView, PageGenerator, Page, TransactionConfirmView
from utils.receipts import process_receipt
from utils.rubric import fetch_event_tickets, paid_tickets_total, RubricAPIError
from utils.society import (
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
class Transactions(commands.GroupCog, name="transactions"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="add_expense", description="Add expense. (ONLY SUPPORTS ONE RECEIPT PER TRANSACTION)",
                        extras={"permission": Permission.ACCOUNTING})
    @app_commands.choices(category=[app_commands.Choice(name=name, value=name) for name in EXPENSE_CATEGORY_LABELS])
    @app_commands.describe(receipt="Receipt to add.",
                           category="Category of expense.",
                           event_id="Event ID to add to.",
                           portfolio="Portfolio to add to (if event is provided, it will only be added when committed).",
                           person="Who paid out of pocket (expense: society owes them) or holds the money (income: they owe society).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.ACCOUNTING)
    async def add_expense(self, interaction: Interaction,
                        receipt: Attachment,
                        category: str,
                        event_id: str | None = None,
                        portfolio: PortfolioOptionalInput = None,
                        person: app_commands.Range[str, 1, 50] | None = None):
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
            event_id=event_id,
            person=person.strip() if person else None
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
                           clear_person="Remove the person from this transaction (Default: False).")
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def edit_transaction(self, interaction: Interaction,
                            transaction_id: str,
                            person: app_commands.Range[str, 1, 50] | None = None,
                            clear_person: bool = False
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


async def setup(bot: commands.Bot):
    await bot.add_cog(Transactions(bot))
