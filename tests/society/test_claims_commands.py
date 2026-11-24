import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import discord
import pytest

from cogs.society.claims import Claims
from cogs.society.member import Member
from cogs.society.exec import Exec
from cogs.society.transactions import Transactions
from database import database, Claim, Permission
from modals.society import EXPENSE_CATEGORY_LABELS
from tests.society.harness import invoke_modal, FakeInteraction, FakeMember, grant, invoke
from utils.permissions import PermissionError
from utils.society.google import GoogleHttpError
from utils.society.portal import now

CATEGORY = EXPENSE_CATEGORY_LABELS[0]
OCR: dict = {}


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
    async def ocr(_):
        return dict(OCR)
    monkeypatch.setattr("cogs.society.transactions.process_receipt", ocr)
    monkeypatch.setattr("cogs.society.claims.upload_file_to_drive", upload)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", delete)
    return state


@pytest.fixture
async def cog(soc, drive):
    await invoke(Exec(soc.bot).set_channels, FakeInteraction(soc.bot, soc.exec),
                 exec_channel=soc.exec_channel, reminders=False)
    await grant(soc.guild, soc.member_role, Permission.CLAIMS)
    soc.transactions = Transactions(soc.bot)
    return Claims(soc.bot)


async def save_bank(soc, cog, user, bsb="123-456", account_number="12345678"):
    itx = FakeInteraction(soc.bot, user)
    await invoke_modal(Member(soc.bot).bank_details, itx, {"account_name", "bsb", "account_number", "pay_id"}, account_name="Cy Member", bsb=bsb, account_number=account_number)
    return itx


async def submit(soc, cog, user=None, press=None, receipt=None, amount=23.5, supplier="Coles", date=None, accept=True, **kwargs):
    OCR.clear()
    OCR.update(total_amount=str(amount), merchant_name=supplier, transaction_date=date or now().strftime("%d/%m/%Y"),
               line_items=[{"item_name": "Snacks", "item_quantity": 1, "item_price": str(amount)}])
    itx = FakeInteraction(soc.bot, user or soc.member, press=press)
    await invoke(soc.transactions.add_expense, itx, receipt=receipt or FakeAttachment(), category=CATEGORY, claim=True, **kwargs)
    if accept:  # most tests are about what happens after an exec has let it through
        for claim in await database.claims.list(soc.guild.id, ["PENDING_APPROVAL"]):
            await invoke(cog.accept, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)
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
    assert "BSB has to be 6 digits and the account number 4-10 digits" in itx.text()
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
    assert "save your bank details first" in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == []


@pytest.mark.parametrize("kwargs, error", [
    ({"amount": 0}, "more than $0"),
    ({"amount": -5}, "more than $0"),
    ({"amount": 1e9}, "more than $0"),
    ({"date": (now() + timedelta(days=2)).strftime("%d/%m/%Y")}, "in the future"),
    ({"receipt": FakeAttachment("r.txt", "text/plain")}, "image or PDF"),
    ({"receipt": FakeAttachment("r", None)}, "image or PDF"),
    ({"event_id": "999"}, "/event prepare 999"),
    ({"portfolio": "Socials"}, "/transactions portfolio create Socials"),
])
async def test_submit_rejects_bad_input(soc, cog, drive, kwargs, error):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, **kwargs)
    assert error in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == []


async def test_submit_policy_cancel_saves_nothing(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, press=["Confirm", "cancel"])
    assert "no alcohol" in itx.text() and "account ending in 678" in itx.text()
    assert "cancelled, nothing submitted" in itx.text()
    assert await database.claims.get_all() == [] and drive["uploads"] == [] and soc.exec_channel.sent == []


async def test_submit_happy_path(soc, cog, drive):
    await database.society.create_portfolio(soc.guild.id, "Socials")
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, portfolio="Socials")
    assert "submitted $23.50" in itx.text()
    claim = await only_claim()
    assert (claim.amount, claim.supplier, claim.portfolio, claim.status, claim.receipt_id, claim.submitter_id) == (
        Decimal("23.50"), "Coles", "Socials", "REIMBURSEMENT_PENDING", "drive-1", soc.member.id)
    assert drive["uploads"] == [(b"\x89PNG", "receipt.png", "image/png", "receipts")]
    posted = soc.exec_channel.sent[-1].embed
    assert posted is not None and posted.title == "Reimbursement to pay: $23.50 to Cy Member"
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
    with pytest.raises(PermissionError):
        await invoke(cog.accept, FakeInteraction(soc.bot, soc.member), claim_id="x")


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
    assert "can't be more than the total" in itx.text()

    await submit(soc, cog, alcohol_amount=10, foreign_amount=" USD 15.00 ")
    claim = await only_claim()
    assert (claim.alcohol_amount, claim.foreign_amount) == (Decimal("10.00"), "USD 15.00")
    await invoke(cog.pay, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    t = society.transactions[(await only_claim()).transaction_id]
    assert (t.alcohol_amount, t.foreign_amount) == (Decimal("10.00"), "USD 15.00")


async def test_pay_puts_the_claim_back_if_recording_crashes(soc, cog, monkeypatch):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)

    async def crash(*_, **__):
        raise RuntimeError("database went away")
    monkeypatch.setattr(database.society, "add_transaction", crash)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=(await only_claim()).id)

    assert "couldn't record the expense" in itx.text()
    claim = await only_claim()
    assert (claim.status, claim.decided_by, claim.transaction_id) == ("REIMBURSEMENT_PENDING", None, None)


async def test_submit_list_pay_flow(soc, cog):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()

    listing = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_claims, listing)
    assert claim.id in listing.text()

    # cancelling the transfer confirmation changes nothing
    itx = FakeInteraction(soc.bot, soc.exec, press=["cancel"])
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "BSB 123-456" in itx.text()
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "marked paid" in itx.text()
    paid = await only_claim()
    assert (paid.status, paid.decided_by) == ("REIMBURSED", soc.exec.id) and paid.transaction_id
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and paid.transaction_id in society.transactions
    transaction = society.transactions[paid.transaction_id]
    assert (transaction.type, transaction.amount, transaction.receipt_id, transaction.person, transaction.settled) == (
        "DR", Decimal("23.50"), "drive-1", "Cy Member", True)
    assert "got paid" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "not waiting to be paid" in itx.text()


async def test_pay_blocks_own_claim_and_missing_bank(soc, cog):
    await save_bank(soc, cog, soc.exec)
    await submit(soc, cog, user=soc.exec)
    own = await only_claim()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=own.id)
    assert "another exec" in itx.text()

    # claimant deleted their bank details after submitting
    await database.bank_accounts.delete_by_id(soc.exec.id)
    itx = FakeInteraction(soc.bot, soc.admin)
    await invoke(cog.pay, itx, claim_id=own.id)
    assert "no bank details saved" in itx.text()
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"

    itx = FakeInteraction(soc.bot, soc.admin)
    await invoke(cog.pay, itx, claim_id="missing")
    assert "claim not found" in itx.text()


async def test_pay_rolls_back_when_expense_cant_be_recorded(soc, cog):
    await database.society.create_portfolio(soc.guild.id, "Socials")
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, portfolio="Socials")
    claim = await only_claim()
    await database.society.delete_portfolio(soc.guild.id, "Socials")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "couldn't record the expense" in itx.text()
    back = await only_claim()
    assert (back.status, back.decided_by, back.transaction_id) == ("REIMBURSEMENT_PENDING", None, None)


# --- reject ---

async def test_reject(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)
    claim = await only_claim()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.reject, itx, claim_id=claim.id, reason="Alcohol")
    assert "claim rejected" in itx.text()
    assert drive["deleted"] == [claim.receipt_id]  # never paid, so its receipt goes
    rejected = await only_claim()
    assert (rejected.status, rejected.decided_by) == ("REJECTED", soc.exec.id)
    assert "reason: Alcohol" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.reject, itx, claim_id=claim.id)
    assert "already decided" in itx.text()


# --- accepting ---

async def test_member_claim_waits_for_an_exec(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    itx = await submit(soc, cog, accept=False)
    assert "needs to accept it" in itx.text()
    claim = await only_claim()
    assert (claim.status, claim.claimant_name) == ("PENDING_APPROVAL", "Cy Member")
    assert f"/claims accept {claim.id}" in (soc.exec_channel.sent[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "not waiting to be paid" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.reject, itx, claim_id=claim.id)
    assert "you need EXEC to reject this claim" in itx.text() and (await only_claim()).status == "PENDING_APPROVAL"

    await invoke(cog.accept, FakeInteraction(soc.bot, soc.exec), claim_id=claim.id)
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"
    assert "accepted" in (soc.member.dms[-1].embed.description or "")
    assert f"/claims pay {claim.id}" in (soc.exec_channel.sent[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.accept, itx, claim_id=claim.id)
    assert "not waiting to be accepted" in itx.text()


async def test_exec_claim_skips_acceptance(soc, cog, drive):
    await save_bank(soc, cog, soc.exec)
    await submit(soc, cog, user=soc.exec, accept=False)
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING"


async def test_clear_bank_details(soc, cog):
    await save_bank(soc, cog, soc.member)
    await invoke(Member(soc.bot).clear_bank_details, FakeInteraction(soc.bot, soc.member))
    assert await database.bank_accounts.get_by_id(soc.member.id) is None


# --- delete ---

async def test_delete_own_pending_claim_removes_receipt(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, accept=False)
    claim = await only_claim()

    other = FakeMember(soc.guild, "Other Di")
    itx = FakeInteraction(soc.bot, other)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "can't delete it" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, claim_id=claim.id)
    assert "claim deleted" in itx.text()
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
    assert "claim deleted" in itx.text()
    assert drive["deleted"] == []  # paid claim's receipt belongs to its transaction now
    assert "deleted by an exec" in (soc.member.dms[-1].embed.description or "")

    # drive failure doesnt stop the delete
    await submit(soc, cog)
    pending = await only_claim()

    async def broken(_):
        raise GoogleHttpError.__new__(GoogleHttpError)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", broken)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete, itx, claim_id=pending.id)
    assert "claim deleted" in itx.text() and await database.claims.get_all() == []


async def test_paying_an_old_claim_drops_its_receipt(soc, cog, drive):
    # outside an event a receipt only serves the asset grant, which closes 30 days after purchase
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, date=(now() - timedelta(days=45)).strftime("%d/%m/%Y"))
    claim = await only_claim()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=claim.id)
    assert "receipt not kept" in itx.text() and drive["deleted"] == [claim.receipt_id]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.transactions[(await only_claim()).transaction_id].receipt_id is None


async def test_paying_a_claim_on_a_locked_event_records_it_outside(soc, cog, drive):
    await database.society.prepare_event(soc.guild.id, "900", None)
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, event_id="900")
    await database.society.set_event_end(soc.guild.id, "900", datetime.now(timezone.utc) - timedelta(days=40))
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.pay, itx, claim_id=(await only_claim()).id)
    assert "recorded outside the event" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    transaction = society.transactions[(await only_claim()).transaction_id]  # type: ignore[union-attr]
    assert transaction.event_id is None and transaction.receipt_id is not None  # recent purchase, still grantable


async def test_submitter_cant_delete_accepted_claim(soc, cog, drive):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog)  # accepted, so only accounting can reject/delete it now
    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, claim_id=(await only_claim()).id)
    assert "can't delete it" in itx.text()
    assert (await only_claim()).status == "REIMBURSEMENT_PENDING" and drive["deleted"] == []


async def test_delete_racing_a_status_change_deletes_nothing(soc, cog, drive, monkeypatch):
    await save_bank(soc, cog, soc.member)
    await submit(soc, cog, accept=False)
    stale = await only_claim()
    await database.claims.set_fields(soc.guild.id, stale.id, {"status": "REIMBURSEMENT_PENDING"})

    async def get(*_):
        return stale
    monkeypatch.setattr(database.claims, "get", get)
    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, claim_id=stale.id)
    assert "just updated" in itx.text()
    assert len(await database.claims.get_all()) == 1 and drive["deleted"] == []
