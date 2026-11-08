import io
from datetime import timedelta
from decimal import Decimal

import discord
import pytest

from cogs.society.claims import Claims
from cogs.society.exec import Exec
from database import database, Claim
from modals.society import EXPENSE_CATEGORY_LABELS
from tests.society.harness import FakeInteraction, FakeMember, invoke
from utils.permissions import PermissionError
from utils.society.google import GoogleHttpError
from utils.society.portal import now

CATEGORY = EXPENSE_CATEGORY_LABELS[0]


class FakeAttachment:
    def __init__(self, filename="receipt.png", content_type: str | None = "image/png", data=b"\x89PNG"):
        self.filename, self.content_type, self.size, self.url = filename, content_type, len(data), f"https://cdn/{filename}"
        self._data = data

    async def read(self):
        return self._data

    async def to_file(self):
        return discord.File(io.BytesIO(self._data), filename=self.filename)


@pytest.fixture
def drive(monkeypatch):
    """Fake google drive: records uploads and deletes."""
    state = {"uploads": [], "deleted": []}

    async def upload(stream, name, content_type, folder):
        state["uploads"].append((stream.read(), name, content_type, folder))
        return f"drive-{len(state['uploads'])}"

    async def delete(file_id):
        state["deleted"].append(file_id)
    monkeypatch.setattr("cogs.society.claims.upload_file_to_drive", upload)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", delete)
    return state


@pytest.fixture
async def cog(soc, drive):
    await invoke(Exec(soc.bot).set_channels, FakeInteraction(soc.bot, soc.exec),
                 exec_channel=soc.exec_channel, reminders=False)
    return Claims(soc.bot)


async def save_bank(soc, cog, user, bsb="123-456", account_number="12345678"):
    itx = FakeInteraction(soc.bot, user)
    await invoke(cog.bank_details, itx, account_name="Cy Member", bsb=bsb, account_number=account_number)
    return itx


async def submit(soc, cog, user=None, press=None, receipt=None, **kwargs):
    args = dict(amount=23.5, supplier="Coles", description="Snacks for games night", category=CATEGORY)
    itx = FakeInteraction(soc.bot, user or soc.member, press=press)
    await invoke(cog.submit, itx, receipt=receipt or FakeAttachment(), **(args | kwargs))
    return itx


async def only_claim() -> Claim:
    claims = await database.claims.get_all()
    assert len(claims) == 1, claims
    return claims[0]


# --- bank_details ---

@pytest.mark.parametrize("bsb, account", [("12345", "12345678"), ("12-3456", "12345678"), ("abc-def", "12345678"),
                                          ("123-456", "123"), ("123-456", "12345678901"), ("123-456", "12-34")])
async def test_bank_details_rejects_bad_numbers(soc, cog, bsb, account):
    itx = await save_bank(soc, cog, soc.member, bsb, account)
    assert "BSB must be 6 digits" in itx.text()
    assert await database.bank_accounts.get_by_id(soc.member.id) is None


async def test_bank_details_saves_normalised(soc, cog):
    itx = await save_bank(soc, cog, soc.member, " 123456 ", "1234 5678")
    assert "ending in 678" in itx.text() and itx.last.ephemeral
    bank = await database.bank_accounts.get_by_id(soc.member.id)
    assert bank is not None and (bank.bsb, bank.account_number, bank.account_name) == ("123-456", "12345678", "Cy Member")
    # stored encrypted, not in the clear
    raw = await database.bank_accounts._col.find_one({"_id": soc.member.id})
    assert raw is not None and raw["account_number"] != "12345678"

    await save_bank(soc, cog, soc.member, "654-321", "87654321")  # overwrite
    bank = await database.bank_accounts.get_by_id(soc.member.id)
    assert bank is not None and bank.bsb == "654-321"


# --- submit ---

async def test_submit_needs_bank_details(soc, cog, drive):
    itx = await submit(soc, cog)
    assert "Save your bank details first" in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == []


@pytest.mark.parametrize("kwargs, error", [
    ({"amount": 0}, "more than $0"),
    ({"amount": -5}, "more than $0"),
    ({"amount": 1e9}, "more than $0"),
    ({"date": "yesterday"}, "isn't `YYYY-MM-DD HH:MM`"),
    ({"date": (now() + timedelta(days=2)).strftime("%Y-%m-%d")}, "in the future"),
    ({"receipt": FakeAttachment("r.txt", "text/plain")}, "image or PDF"),
    ({"receipt": FakeAttachment("r", None)}, "image or PDF"),
    ({"event_id": "999"}, "Event 999 hasn't been prepared"),
    ({"portfolio": "Socials"}, "Portfolio Socials doesn't exist"),
])
async def test_submit_rejects_bad_input(soc, cog, drive, kwargs, error):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, **kwargs)
    assert error in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == []


async def test_submit_policy_cancel_saves_nothing(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, press=["Cancel"])
    assert "No alcohol" in itx.text() and "Account ending in 678" in itx.text()
    assert "Cancelled, nothing was submitted" in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == [] and soc.exec_channel.sent == []


async def test_submit_happy_path(soc, cog, drive):
    await database.society.create_portfolio(soc.guild.id, "Socials")
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, portfolio="Socials", date=now().strftime("%Y-%m-%d"),
                       receipt=FakeAttachment("receipt.pdf", "application/pdf", b"%PDF"))
    assert "Submitted: $23.50" in itx.text()
    claim = await only_claim()
    assert (claim.amount, claim.supplier, claim.portfolio, claim.status, claim.receipt_id, claim.submitter_id) == (
        Decimal("23.50"), "Coles", "Socials", "REIMBURSEMENT_PENDING", "drive-1", soc.member.id)
    assert drive["uploads"] == [(b"%PDF", "receipt.pdf", "application/pdf", "receipts")]
    posted = soc.exec_channel.sent[-1].embed
    assert posted is not None and posted.title == "Reimbursement to pay: $23.50 to Member Cy"
    assert f"/claims pay {claim.id}" in (posted.description or "")


async def test_submit_for_prepared_event(soc, cog):
    await database.society.prepare_event(soc.guild.id, "77", None)
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, event_id="77")
    assert (await only_claim()).event_id == "77"


# --- list ---

async def test_list_scopes_and_closed(soc, cog):
    await save_bank(soc, cog, soc.member)
    await save_bank(soc, cog, soc.exec)
    await submit(soc, cog, supplier="Member shop")
    await submit(soc, cog, user=soc.exec, supplier="Exec shop")

    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_claims, mine)
    assert "Member shop" in mine.text() and "Exec shop" not in mine.text()

    everyone = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_claims, everyone)
    assert "Member shop" in everyone.text() and "Exec shop" in everyone.text()

    claim = next(c for c in await database.claims.get_all() if c.supplier == "Member shop")
    await invoke(cog.reject, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)
    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_claims, mine)
    assert "No Results" in mine.text()
    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_claims, mine, include_closed=True)
    assert "Member shop (rejected)" in mine.text()


# --- pay ---

async def test_pay_needs_accounting(soc, cog):
    with pytest.raises(PermissionError):
        await invoke(cog.pay, FakeInteraction(soc.bot, soc.member), claim_id="x")
    for command in (cog.reject,):
        with pytest.raises(PermissionError):
            await invoke(command, FakeInteraction(soc.bot, soc.member), claim_id="x")


async def test_pay_records_expense_for_new_society(soc, cog):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    await invoke(cog.pay, FakeInteraction(soc.bot, soc.exec), claim_id=(await only_claim()).id)
    paid = await only_claim()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and paid.transaction_id in society.transactions


async def test_alcohol_and_overseas_carry_onto_the_expense(soc, cog):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, alcohol_amount=30)
    assert "alcohol part can't be more than the total" in itx.text()

    await submit(soc, cog, alcohol_amount=10, foreign_amount=" USD 15.00 ")
    claim = await only_claim()
    assert (claim.alcohol_amount, claim.foreign_amount) == (Decimal("10.00"), "USD 15.00")
    await invoke(cog.pay, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    t = society.transactions[(await only_claim()).transaction_id]
    assert (t.alcohol_amount, t.foreign_amount) == (Decimal("10.00"), "USD 15.00")


async def test_submit_list_pay_flow(soc, cog):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()

    listing = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_claims, listing)
    assert claim.id in listing.text()

    # cancelling the transfer confirmation changes nothing
    itx = FakeInteraction(soc.bot, soc.exec, press=["Cancel"])
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "BSB 123-456" in itx.text()
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "Marked paid" in itx.text()
    paid = await only_claim()
    assert (paid.status, paid.decided_by) == ("REIMBURSED", soc.exec.id) and paid.transaction_id
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and paid.transaction_id in society.transactions
    transaction = society.transactions[paid.transaction_id]
    assert (transaction.type, transaction.amount, transaction.receipt_id, transaction.person, transaction.settled) == (
        "DR", Decimal("23.50"), "drive-1", "Member Cy", True)
    assert "has been reimbursed" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "isn't waiting to be paid" in itx.text()


async def test_pay_blocks_own_claim_and_missing_bank(soc, cog):
    await save_bank(soc, cog, soc.exec)
    await submit(soc, cog, user=soc.exec)
    own = await only_claim()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=own.id)
    assert "Another executive" in itx.text()

    # claimant deleted their bank details after submitting
    await database.bank_accounts.delete_by_id(soc.exec.id)
    itx = FakeInteraction(soc.bot, soc.admin)
    await invoke(cog.pay, itx, claim_id=own.id)
    assert "no bank details saved" in itx.text()
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"

    itx = FakeInteraction(soc.bot, soc.admin)
    await invoke(cog.pay, itx, claim_id="missing")
    assert "Claim not found" in itx.text()


async def test_pay_rolls_back_when_expense_cant_be_recorded(soc, cog):
    await database.society.create_portfolio(soc.guild.id, "Socials")
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, portfolio="Socials")
    claim = await only_claim()
    await database.society.delete_portfolio(soc.guild.id, "Socials")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "Couldn't record the expense" in itx.text()
    back = await only_claim()
    assert (back.status, back.decided_by, back.transaction_id) == ("REIMBURSEMENT_PENDING", None, None)


# --- reject ---

async def test_reject(soc, cog):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.reject, itx, claim_id=claim.id, reason="Alcohol")
    assert "Claim rejected" in itx.text()
    rejected = await only_claim()
    assert (rejected.status, rejected.decided_by) == ("REJECTED", soc.exec.id)
    assert "Reason: Alcohol" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.reject, itx, claim_id=claim.id)
    assert "isn't waiting to be paid" in itx.text()


# --- delete ---

async def test_delete_own_pending_claim_removes_receipt(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()

    other = FakeMember(soc.guild, "Other Di")
    itx = FakeInteraction(soc.bot, other)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "can't delete it" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "Claim deleted" in itx.text()
    assert await database.claims.get_all() == [] and drive["deleted"] == ["drive-1"]
    assert soc.member.dms == []


async def test_delete_rules_for_closed_and_paid_claims(soc, cog, drive, monkeypatch):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()
    await invoke(cog.pay, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "can't delete it" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "Claim deleted" in itx.text()
    assert drive["deleted"] == []  # the paid claim's receipt belongs to its transaction now
    assert "deleted by an executive" in (soc.member.dms[-1].embed.description or "")

    # a drive failure doesn't stop the delete
    await submit(soc, cog)
    pending = await only_claim()

    async def broken(_):
        raise GoogleHttpError.__new__(GoogleHttpError)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", broken)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete, itx, claim_id=pending.id)
    assert "Claim deleted" in itx.text() and await database.claims.get_all() == []
