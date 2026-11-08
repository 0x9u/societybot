import io
import re
from decimal import Decimal

from discord import app_commands, Attachment, Embed, Interaction
from utils.categories import SOCIETY
from discord.ext import commands

from database import database, Permission, Claim, Transaction, BankAccount
from modals.society import EXPENSE_CATEGORY_LABELS
from utils.embeds import error_embed, success_embed
from utils.society.google import upload_file_to_drive, delete_file_from_drive, GoogleHttpError
from utils.permissions import has_permission, user_has_permission
from utils.society.society import event_id_autocomplete, PortfolioOptionalInput
from utils.society.portal import (now, parse_date, notify_user, notify_execs, audit, status_label,
                          claim_autocomplete, PORTAL_COLOR, grant_summary)
from utils.society.grants import claim_warning
from views import PaginationView, PageGenerator, Page
from views.portal import ConfirmView
from cogs.society.requests import confirm_policy

MAX_CLAIM = Decimal("99999999.99")
BSB_REGEX = re.compile(r"^\d{3}-?\d{3}$")
ACCOUNT_REGEX = re.compile(r"^\d{4,10}$")


def bank_line(bank: BankAccount) -> str:
    return (f"{bank.account_name} / BSB {bank.bsb} · Acct {bank.account_number}"
            + (f" / PayID {bank.pay_id}" if bank.pay_id else ""))

def claim_embed(c: Claim) -> Embed:
    embed = Embed(title=f"Claim: ${c.amount:.2f}", description=c.description[:4096], color=PORTAL_COLOR)
    embed.add_field(name="Where", value=c.supplier[:1024])
    embed.add_field(name="When", value=f"{c.expense_date:%d/%m/%Y}")
    embed.add_field(name="Category", value=c.category)
    if c.event_id:
        embed.add_field(name="Event", value=c.event_id)
    if c.portfolio:
        embed.add_field(name="Portfolio", value=c.portfolio)
    if c.alcohol_amount:
        embed.add_field(name="Alcohol", value=f"${c.alcohol_amount:.2f}")
    if c.foreign_amount:
        embed.add_field(name="Overseas", value=f"Originally {c.foreign_amount}")
    embed.add_field(name="Status", value=status_label(c.status))
    embed.add_field(name="Claimant", value=f"<@{c.submitter_id}>")
    embed.set_footer(text=f"Claim {c.id}")
    return embed


async def grant_warning(guild_id: int) -> str | None:
    # pending claims already count, so nothing extra is added; no rubric just means no warning
    summary = await grant_summary(guild_id)
    return None if isinstance(summary, str) else claim_warning(summary, Decimal("0"))


class Claims(commands.GroupCog, name="claims", description="Reimbursement claims", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="bank_details", description="Save the bank account your reimbursements are paid to.")
    @app_commands.describe(bsb="6 digits, e.g. 123-456", account_number="4-10 digits")
    async def bank_details(self, interaction: Interaction, account_name: app_commands.Range[str, 1, 100],
                           bsb: str, account_number: str, pay_id: app_commands.Range[str, 1, 100] | None = None):
        await interaction.response.defer(ephemeral=True)
        bsb, account_number = bsb.strip(), account_number.strip().replace(" ", "")
        if not BSB_REGEX.match(bsb) or not ACCOUNT_REGEX.match(account_number):
            await interaction.followup.send(embed=error_embed("BSB must be 6 digits and the account number 4-10 digits."))
            return
        digits = bsb.replace("-", "")
        bank = BankAccount(_id=interaction.user.id, account_name=account_name.strip(),
                           bsb=f"{digits[:3]}-{digits[3:]}", account_number=account_number, pay_id=pay_id)
        await database.bank_accounts.update_by_id(interaction.user.id, bank, upsert=True)
        await interaction.followup.send(embed=success_embed(
            f"Saved. Reimbursements go to the account ending in {account_number[-3:]}."))

    @app_commands.command(name="submit", description="Claim back money you spent for the society.")
    @app_commands.describe(amount="Total paid, e.g. 23.50", supplier="Where you bought it",
                           description="What it was for", date="Purchase date, YYYY-MM-DD (default today)",
                           event_id="Prepared event this was for", portfolio="Portfolio this was for",
                           alcohol_amount="How much of the total was alcohol, if any",
                           foreign_amount="Bought overseas? The amount in its original currency, e.g. USD 20.00")
    @app_commands.choices(category=[app_commands.Choice(name=n, value=n) for n in EXPENSE_CATEGORY_LABELS])
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @app_commands.guild_only()
    async def submit(self, interaction: Interaction, amount: float, supplier: app_commands.Range[str, 1, 500],
                     description: app_commands.Range[str, 1, 2000], receipt: Attachment, category: str,
                     date: str | None = None, event_id: str | None = None, portfolio: PortfolioOptionalInput = None,
                     alcohol_amount: app_commands.Range[float, 0] | None = None,
                     foreign_amount: app_commands.Range[str, 1, 50] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        value = Decimal(str(amount)).quantize(Decimal("0.01"))
        if not (0 < value <= MAX_CLAIM):
            await interaction.followup.send(embed=error_embed("Amount must be more than $0."))
            return
        alcohol = Decimal(str(alcohol_amount or 0)).quantize(Decimal("0.01"))
        if alcohol > value:
            await interaction.followup.send(embed=error_embed("The alcohol part can't be more than the total."))
            return
        try:
            expense_date = parse_date(date) if date else now().date()
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if expense_date > now().date():
            await interaction.followup.send(embed=error_embed("The purchase date is in the future."))
            return
        if receipt.content_type is None or not receipt.content_type.startswith(("image", "application/pdf")):
            await interaction.followup.send(embed=error_embed("The receipt must be an image or PDF."))
            return

        society = await database.society.get_by_id(interaction.guild.id)
        if event_id is not None and (society is None or event_id not in society.event_transactions):
            await interaction.followup.send(embed=error_embed(f"Event {event_id} hasn't been prepared, ask an exec."))
            return
        if portfolio is not None and (society is None or portfolio not in society.portfolio_transactions):
            await interaction.followup.send(embed=error_embed(f"Portfolio {portfolio} doesn't exist."))
            return

        bank = await database.bank_accounts.get_by_id(interaction.user.id)
        if bank is None:
            await interaction.followup.send(embed=error_embed("Save your bank details first with `/claims bank_details`."))
            return

        draft = Claim(guild_id=interaction.guild.id, submitter_id=interaction.user.id, amount=value,
                      supplier=supplier, description=description, expense_date=expense_date,
                      category=category, event_id=event_id, portfolio=portfolio, receipt_id="",
                      alcohol_amount=alcohol, foreign_amount=foreign_amount.strip() if foreign_amount else None)
        summary = claim_embed(draft)
        summary.add_field(name="Paid to", value=f"Account ending in {bank.account_number[-3:]}")
        if not await confirm_policy(interaction, "TREASURY", summary):
            return

        draft.receipt_id = await upload_file_to_drive(io.BytesIO(await receipt.read()), receipt.filename,
                                                      receipt.content_type, "receipts")
        await database.claims.insert(draft)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "claim", draft.id, f"${value}")
        warning = await grant_warning(interaction.guild.id)
        await notify_execs(self.bot, interaction.guild.id,
                           f"Reimbursement to pay: ${value:.2f} to {interaction.user.display_name}",
                           f"{supplier}: {description[:200]}\nPay it with `/claims pay {draft.id}`."
                           + (f"\n\n{warning}" if warning else ""))
        await interaction.followup.send(embed=success_embed(
            f"Submitted: ${value:.2f}. The executives have it, and you'll get a DM when it's paid."))

    @app_commands.command(name="list", description="List claims (yours, unless you do accounting).")
    @app_commands.guild_only()
    async def list_claims(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        accounting = await user_has_permission(interaction, Permission.ACCOUNTING)
        claims = await database.claims.list(interaction.guild.id,
                                            None if include_closed else ["REIMBURSEMENT_PENDING"],
                                            None if accounting else interaction.user.id)
        claims.sort(key=lambda c: c.updated_at)

        async def pages() -> PageGenerator:
            for c in claims:
                yield Page(name=f"${c.amount:.2f} {c.supplier} ({status_label(c.status)}) `{c.id}`",
                           value=f"{c.description[:200]}\n{c.expense_date:%d/%m/%Y}, {c.category}, by <@{c.submitter_id}>")
        view = await PaginationView.create(interaction, pages(), title="Claims", description="Oldest first.",
                                           ephemeral=True)
        await view.wait()

    @app_commands.command(name="pay", description="Mark a claim reimbursed; it's recorded as a settled expense.",
                          extras={"permission": Permission.ACCOUNTING})
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def pay(self, interaction: Interaction, claim_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.get(interaction.guild.id, claim_id)
        if claim is None or claim.status != "REIMBURSEMENT_PENDING":
            await interaction.followup.send(embed=error_embed("Claim not found, or it isn't waiting to be paid."))
            return
        # shortcut: always blocks self-payout, the portal allows it when you're the only exec
        if claim.submitter_id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("Another executive marks your own claim as paid."))
            return
        bank = await database.bank_accounts.get_by_id(claim.submitter_id)
        if bank is None:
            await interaction.followup.send(embed=error_embed("The claimant has no bank details saved."))
            return

        view = ConfirmView(interaction.user.id, "It's been transferred")
        warning = await grant_warning(interaction.guild.id)
        await interaction.followup.send(embed=Embed(
            title=f"Paying ${claim.amount:.2f}", color=PORTAL_COLOR,
            description=f"To: {bank_line(bank)}\nConfirm this has been transferred?"
                        + (f"\n\n{warning}" if warning else "")), view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            return

        # claim it first, so two execs can't both record it
        claim = await database.claims.set_fields(interaction.guild.id, claim_id,
                                                 {"status": "REIMBURSED", "decided_by": interaction.user.id},
                                                 ["REIMBURSEMENT_PENDING"])
        if claim is None:
            await interaction.followup.send(embed=error_embed("This claim was just updated by someone else."))
            return

        member = interaction.guild.get_member(claim.submitter_id)
        transaction = Transaction(type="DR", amount=claim.amount, date=claim.expense_date, category=claim.category,
                                  description=f"Reimbursement: {claim.supplier} - {claim.description}"[:200],  # TransactionForm max
                                  event_id=claim.event_id, portfolio=claim.portfolio, receipt_id=claim.receipt_id,
                                  person=member.display_name if member else str(claim.submitter_id), settled=True,
                                  alcohol_amount=claim.alcohol_amount, foreign_amount=claim.foreign_amount)
        if (err := await database.society.add_transaction(interaction.guild.id, transaction)) is not None:
            # put it back so it can be paid once fixed
            await database.claims.set_fields(interaction.guild.id, claim_id,
                                             {"status": "REIMBURSEMENT_PENDING", "decided_by": None})
            await interaction.followup.send(embed=error_embed(f"Couldn't record the expense: {err}"))
            return
        await database.claims.set_fields(interaction.guild.id, claim_id, {"transaction_id": transaction.id})
        await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", "claim", claim_id,
                    f"REIMBURSEMENT_PENDING -> REIMBURSED, transaction {transaction.id}")
        await notify_user(self.bot, claim.submitter_id, "Reimbursement paid",
                          f"Your claim for ${claim.amount:.2f} ({claim.supplier}) has been reimbursed.")
        await interaction.followup.send(embed=success_embed(
            f"Marked paid and recorded as transaction `{transaction.id}`."), ephemeral=True)

    @app_commands.command(name="reject", description="Reject a claim.", extras={"permission": Permission.ACCOUNTING})
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def reject(self, interaction: Interaction, claim_id: str, reason: app_commands.Range[str, 1, 500] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.set_fields(interaction.guild.id, claim_id,
                                                 {"status": "REJECTED", "decided_by": interaction.user.id},
                                                 ["REIMBURSEMENT_PENDING"])
        if claim is None:
            await interaction.followup.send(embed=error_embed("Claim not found, or it isn't waiting to be paid."))
            return
        await audit(interaction.guild.id, interaction.user.id, "REJECT", "claim", claim_id, reason or "")
        await notify_user(self.bot, claim.submitter_id, "Reimbursement rejected",
                          f"Your claim for ${claim.amount:.2f} ({claim.supplier}) was rejected."
                          + (f"\nReason: {reason}" if reason else ""))
        await interaction.followup.send(embed=success_embed("Claim rejected."))

    @app_commands.command(name="delete", description="Delete a claim (yours while pending, or any with accounting).")
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    async def delete(self, interaction: Interaction, claim_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.get(interaction.guild.id, claim_id)
        accounting = await user_has_permission(interaction, Permission.ACCOUNTING)
        if claim is None or not (accounting or (claim.submitter_id == interaction.user.id
                                                and claim.status == "REIMBURSEMENT_PENDING")):
            await interaction.followup.send(embed=error_embed("Claim not found, or you can't delete it."))
            return
        await database.claims.delete(interaction.guild.id, claim_id)
        if claim.transaction_id is None:
            # a paid claim's receipt now belongs to its transaction
            try:
                await delete_file_from_drive(claim.receipt_id)
            except GoogleHttpError:
                pass
        await audit(interaction.guild.id, interaction.user.id, "DELETE", "claim", claim_id,
                    f"${claim.amount} {claim.supplier} ({claim.status})")
        if claim.submitter_id != interaction.user.id:
            await notify_user(self.bot, claim.submitter_id, "Reimbursement Claim Deleted",
                              f"Your claim for ${claim.amount:.2f} ({claim.supplier}) was deleted by an executive.")
        await interaction.followup.send(embed=success_embed("Claim deleted."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Claims(bot))
