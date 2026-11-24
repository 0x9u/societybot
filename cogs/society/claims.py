import io
import logging
import re
from decimal import Decimal

from discord import app_commands, Attachment, Embed, Interaction
from utils.categories import SOCIETY
from discord.ext import commands

from database import database, Permission, Claim, Transaction, BankAccount
from database.society import receipt_still_useful
from utils.embeds import error_embed, success_embed
from utils.society.google import upload_file_to_drive, delete_file_from_drive, GoogleHttpError
from utils.society.receipts import compress_receipt
from utils.permissions import has_permission, user_has_permission
from utils.society.portal import (now, notify_user, notify_execs, audit, status_label,
                          claim_autocomplete, PORTAL_COLOR, grant_summary, NOT_NOTIFIED)
from utils.society.grants import claim_warning
from views import PaginationView, PageGenerator, Page
from views.portal import ConfirmView
from cogs.society.requests import confirm_policy

MAX_CLAIM = Decimal("99999999.99")
OPEN_CLAIMS = ["PENDING_APPROVAL", "REIMBURSEMENT_PENDING"]
BSB_REGEX = re.compile(r"^\d{3}-?\d{3}$")
ACCOUNT_REGEX = re.compile(r"^\d{4,10}$")


async def delete_receipt(receipt_id: str) -> None:
    try:  # claim already decided, a stray file shouldnt look like a failure
        await delete_file_from_drive(receipt_id)
    except GoogleHttpError:
        logging.warning(f"Unable to delete receipt {receipt_id}")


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
        embed.add_field(name="Overseas", value=f"originally {c.foreign_amount}")
    embed.add_field(name="Status", value=status_label(c.status))
    embed.add_field(name="Claimant", value=f"<@{c.submitter_id}>")
    embed.set_footer(text=f"Claim {c.id}")
    return embed


async def grant_warning(guild_id: int) -> str | None:
    # pending claims already count so nothing extra added, no rubric just means no warning
    summary = await grant_summary(guild_id)
    return None if isinstance(summary, str) else claim_warning(summary, Decimal("0"))


async def notify_payable(bot, claim: Claim) -> str | None:
    warning = await grant_warning(claim.guild_id)
    return await notify_execs(bot, claim.guild_id, f"Reimbursement to pay: ${claim.amount:.2f} to {claim.claimant_name}",
                       f"{claim.supplier}: {claim.description[:200]}\npay it with `/claims pay {claim.id}`"
                       + (f"\n\n{warning}" if warning else ""))


async def file_claim(interaction: Interaction, transaction: Transaction, supplier: str, bank: BankAccount,
                     receipt_bytes: bytes, receipt: Attachment) -> None:
    assert interaction.guild is not None
    value = transaction.amount.quantize(Decimal("0.01"))
    problem = ("amount has to be more than $0, hit **Edit** to fix it" if not 0 < value <= MAX_CLAIM
               else "purchase date is in the future" if transaction.date > now().date() else None)
    if problem:
        await interaction.followup.send(embed=error_embed(problem), ephemeral=True)
        return

    accepted = await user_has_permission(interaction, Permission.EXEC)
    draft = Claim(guild_id=interaction.guild.id, submitter_id=interaction.user.id, amount=value,
                  claimant_name=bank.account_name or "", supplier=supplier, description=transaction.description,
                  expense_date=transaction.date, category=transaction.category, event_id=transaction.event_id,
                  portfolio=transaction.portfolio, receipt_id="", alcohol_amount=transaction.alcohol_amount,
                  foreign_amount=transaction.foreign_amount,
                  status="REIMBURSEMENT_PENDING" if accepted else "PENDING_APPROVAL")
    summary = claim_embed(draft)
    summary.add_field(name="Paid to", value=f"account ending in {(bank.account_number or '')[-3:]}")
    if not await confirm_policy(interaction, "TREASURY", summary):
        return

    data, name, mimetype = await compress_receipt(receipt_bytes, receipt.filename,
                                                  receipt.content_type or "application/octet-stream")
    draft.receipt_id = await upload_file_to_drive(io.BytesIO(data), name, mimetype, "receipts")
    await database.claims.insert(draft)
    await audit(interaction.guild.id, interaction.user.id, "CREATE", "claim", draft.id, f"${value}")
    if accepted:
        notified = await notify_payable(interaction.client, draft)
    else:
        notified = await notify_execs(interaction.client, interaction.guild.id,
                                      f"Claim to accept: ${value:.2f} from {draft.claimant_name}",
                                      f"{supplier}: {transaction.description[:200]}\n"
                                      f"`/claims accept {draft.id}` or `/claims reject {draft.id}`")
    await interaction.followup.send(embed=success_embed(
        f"submitted ${value:.2f}, " + ("execs have it, you will get a DM when it's paid" if accepted
                                        else "an exec needs to accept it, you will get a DM when they do")
        + ("" if notified else NOT_NOTIFIED)),
        ephemeral=True)


class Claims(commands.GroupCog, name="claims", description="reimbursement claims", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="list", description="list claims (just yours unless you do accounting)")
    @app_commands.guild_only()
    async def list_claims(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        accounting = await user_has_permission(interaction, Permission.ACCOUNTING)
        claims = await database.claims.list(interaction.guild.id,
                                            None if include_closed else OPEN_CLAIMS,
                                            None if accounting else interaction.user.id)
        claims.sort(key=lambda c: c.updated_at)

        async def pages() -> PageGenerator:
            for c in claims:
                yield Page(name=f"${c.amount:.2f} {c.supplier[:100]} ({status_label(c.status)}) `{c.id}`",
                           value=f"{c.description[:200]}\n{c.expense_date:%d/%m/%Y}, {c.category}, by <@{c.submitter_id}>")
        view = await PaginationView.create(interaction, pages(), title="Claims", description="oldest first",
                                           ephemeral=True)
        await view.wait()

    @app_commands.command(name="accept", description="accept a member's claim for payment")
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def accept(self, interaction: Interaction, claim_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.set_fields(interaction.guild.id, claim_id, {"status": "REIMBURSEMENT_PENDING"},
                                                 ["PENDING_APPROVAL"])
        if claim is None:
            await interaction.followup.send(embed=error_embed("claim not found or it's not waiting to be accepted"))
            return
        await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", "claim", claim_id,
                    "PENDING_APPROVAL -> REIMBURSEMENT_PENDING")
        await notify_payable(self.bot, claim)
        await notify_user(self.bot, claim.guild_id, claim.submitter_id, "Reimbursement accepted",
                          f"your claim for ${claim.amount:.2f} ({claim.supplier}) got accepted, waiting to be paid")
        await interaction.followup.send(embed=success_embed("claim accepted"))

    @app_commands.command(name="pay", description="mark a claim paid, gets recorded as a settled expense")
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.ACCOUNTING)
    async def pay(self, interaction: Interaction, claim_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.get(interaction.guild.id, claim_id)
        if claim is None or claim.status != "REIMBURSEMENT_PENDING":
            await interaction.followup.send(embed=error_embed("claim not found or it's not waiting to be paid"))
            return
        # shortcut: always blocks self-payout, the portal allows it when you're the only exec
        if claim.submitter_id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("can't pay your own claim, another exec has to"))
            return
        bank = await database.bank_accounts.get_by_id(claim.submitter_id)
        if bank is None or not bank.account_number:
            await interaction.followup.send(embed=error_embed("claimant has no bank details saved"))
            return

        view = ConfirmView(interaction.user.id, "It's been transferred")
        warning = await grant_warning(interaction.guild.id)
        await interaction.followup.send(embed=Embed(
            title=f"Paying ${claim.amount:.2f}", color=PORTAL_COLOR,
            description=f"to: {bank_line(bank)}\nhas it been transferred?"
                        + (f"\n\n{warning}" if warning else "")), view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            return

        # claim it first so two execs cant both record it
        claim = await database.claims.set_fields(interaction.guild.id, claim_id,
                                                 {"status": "REIMBURSED", "decided_by": interaction.user.id},
                                                 ["REIMBURSEMENT_PENDING"])
        if claim is None:
            await interaction.followup.send(embed=error_embed("someone else just updated this claim"), ephemeral=True)
            return

        society = await database.society.get_by_id(interaction.guild.id)
        # member is owed either way, an event past its grant deadline is locked so its recorded outside it
        event_id = None if claim.event_id and society and society.is_stale(claim.event_id) else claim.event_id
        # outside an event the receipt is only for the asset grant, which closes 30 days after purchase
        keep_receipt = event_id is not None or receipt_still_useful(claim.expense_date)
        transaction = Transaction(type="DR", amount=claim.amount, date=claim.expense_date, category=claim.category,
                                  description=f"Reimbursement: {claim.supplier} - {claim.description}"[:4000],  # TransactionForm max
                                  event_id=event_id, portfolio=claim.portfolio,
                                  receipt_id=claim.receipt_id if keep_receipt else None,
                                  person=claim.claimant_name or bank.account_name, settled=True,
                                  alcohol_amount=claim.alcohol_amount, foreign_amount=claim.foreign_amount)
        # money already moved, a december claim paid in january still has to be recorded
        try:
            err = await database.society.add_transaction(interaction.guild.id, transaction, allow_past_fy=True,
                                                         needs_receipt=keep_receipt)
        except Exception:
            logging.exception(f"Couldn't record the expense for claim {claim_id}")
            err = "something broke, try again"
        if err is not None:
            # put it back so it can be paid once fixed
            await database.claims.set_fields(interaction.guild.id, claim_id,
                                             {"status": "REIMBURSEMENT_PENDING", "decided_by": None})
            await interaction.followup.send(embed=error_embed(f"couldn't record the expense: {err}"), ephemeral=True)
            return
        await database.claims.set_fields(interaction.guild.id, claim_id, {"transaction_id": transaction.id})
        await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", "claim", claim_id,
                    f"REIMBURSEMENT_PENDING -> REIMBURSED, transaction {transaction.id}")
        await notify_user(self.bot, claim.guild_id, claim.submitter_id, "Reimbursement paid",
                          f"your claim for ${claim.amount:.2f} ({claim.supplier}) got paid")
        notes = ""
        if event_id != claim.event_id:
            notes += f"\nevent {claim.event_id} is past its grant deadline. it was recorded outside the event"
        if not keep_receipt:
            await delete_receipt(claim.receipt_id)
            notes += "\nreceipt not kept. Arc won't take an asset grant for purchases over 30 days old"
        await interaction.followup.send(embed=success_embed(
            f"marked paid, recorded as transaction `{transaction.id}`{notes}"), ephemeral=True)

    @app_commands.command(name="reject", description="reject a claim (Exec before it's accepted, Accounting after)")
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    async def reject(self, interaction: Interaction, claim_id: str, reason: app_commands.Range[str, 1, 500] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        current = await database.claims.get(interaction.guild.id, claim_id)
        if current is None or current.status not in OPEN_CLAIMS:
            await interaction.followup.send(embed=error_embed("claim not found or it's already decided"))
            return
        needed = Permission.EXEC if current.status == "PENDING_APPROVAL" else Permission.ACCOUNTING
        if not await user_has_permission(interaction, needed):
            await interaction.followup.send(embed=error_embed(f"you need {needed.name} to reject this claim"))
            return
        claim = await database.claims.set_fields(interaction.guild.id, claim_id,
                                                 {"status": "REJECTED", "decided_by": interaction.user.id},
                                                 [current.status])
        if claim is None:
            await interaction.followup.send(embed=error_embed("someone else just updated this claim"))
            return
        await audit(interaction.guild.id, interaction.user.id, "REJECT", "claim", claim_id, reason or "")
        await delete_receipt(claim.receipt_id)  # rejected claim is never paid, its receipt would just take up storage
        await notify_user(self.bot, claim.guild_id, claim.submitter_id, "Reimbursement rejected",
                          f"your claim for ${claim.amount:.2f} ({claim.supplier}) got rejected"
                          + (f"\nreason: {reason}" if reason else ""))
        await interaction.followup.send(embed=success_embed("claim rejected"))

    @app_commands.command(name="delete", description="delete a claim (yours while pending, or any if you do accounting)")
    @app_commands.autocomplete(claim_id=claim_autocomplete)
    @app_commands.guild_only()
    async def delete(self, interaction: Interaction, claim_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        claim = await database.claims.get(interaction.guild.id, claim_id)
        accounting = await user_has_permission(interaction, Permission.ACCOUNTING)
        if claim is None or not (accounting or (claim.submitter_id == interaction.user.id
                                                and claim.status == "PENDING_APPROVAL")):
            await interaction.followup.send(embed=error_embed("claim not found or you can't delete it"))
            return
        if not await database.claims.delete(interaction.guild.id, claim_id, claim.status):
            await interaction.followup.send(embed=error_embed("someone else just updated this claim"))
            return
        if claim.transaction_id is None:
            # paid claim's receipt now belongs to its transaction
            try:
                await delete_file_from_drive(claim.receipt_id)
            except GoogleHttpError:
                pass
        await audit(interaction.guild.id, interaction.user.id, "DELETE", "claim", claim_id,
                    f"${claim.amount} {claim.supplier} ({claim.status})")
        if claim.submitter_id != interaction.user.id:
            await notify_user(self.bot, claim.guild_id, claim.submitter_id, "Reimbursement claim deleted",
                              f"your claim for ${claim.amount:.2f} ({claim.supplier}) got deleted by an exec")
        await interaction.followup.send(embed=success_embed("claim deleted"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Claims(bot))
