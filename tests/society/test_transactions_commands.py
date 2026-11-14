"""End to end tests for every /transactions command and the "Add expense from receipt" context menu."""
import asyncio
import io
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import discord
import pytest

from utils.society.receipts import ReceiptOCRError
from discord.ui import Label, Select, TextInput

from cogs.society.transactions import Transactions, sync_ticket_income
from cogs.society.grant import Grant
from database import database, BankAccount, Permission, SocietyConfig, Transaction
from database.portal import Claim
from database.rubric import RubricConfig
from database.society import sydney_today
from tests.society.harness import FakeInteraction, grant, invoke
from utils.permissions import PermissionError
from utils.society.rubric import RubricAPIError

TODAY = sydney_today()
TODAY_STR = TODAY.strftime("%d/%m/%Y")


class Itx(FakeInteraction):
    """FakeInteraction that also fills modal inputs wrapped in a `Label` (the harness only fills bare TextInputs).
    Label inputs are keyed by the label text; a Label'd Select takes the typed value or keeps its default option."""
    def child(self) -> "Itx":
        return Itx(self.client, self.user, self.guild, self.channel, self.modal_values, self.press, self.select, self.log)

    async def _submit_modal(self, modal):
        for item in modal.children:
            if isinstance(item, Label):
                value = self.modal_values.get(item.text)
                if isinstance(item.component, TextInput):
                    item.component._value = value if value is not None else (item.component.default or "")  # type: ignore[attr-defined]
                elif isinstance(item.component, Select):
                    item.component._values = [value] if value is not None else [  # type: ignore[attr-defined]
                        o.value for o in item.component.options if o.default]
        await super()._submit_modal(modal)


def itx(soc, user=None, **kwargs) -> Itx:
    return Itx(soc.bot, user or soc.exec, **kwargs)


def receipt(content_type: str | None = "image/png"):
    async def read():
        return b"\x89PNG fake"
    return SimpleNamespace(content_type=content_type, filename="receipt.png", read=read)


OCR_RESULT = {"transaction_date": f"{TODAY_STR} 14:35","total_amount": "$45.90", "gst_amount": "4.17",
              "line_items": [{"item_name": "Pizza", "item_quantity": 3, "item_price": "15.30"}]}


@pytest.fixture(autouse=True)
def drive(monkeypatch):
    """Google Drive and receipt OCR never hit the network; calls are recorded."""
    d = SimpleNamespace(uploaded=[], downloaded=[], deleted=[], ocr=dict(OCR_RESULT))

    async def upload(_buffer, name, _mimetype, _folder="default"):
        d.uploaded.append(name)
        return f"file-{len(d.uploaded)}"

    async def download(file_id):
        d.downloaded.append(file_id)
        return io.BytesIO(b"img " + file_id.encode()), f"{file_id}.png"

    async def delete(file_id):
        d.deleted.append(file_id)

    async def ocr(_bytes):
        if isinstance(d.ocr, Exception):
            raise d.ocr
        return d.ocr

    for name, fake in (("upload_file_to_drive", upload), ("download_file_from_drive", download),
                       ("delete_file_from_drive", delete), ("process_receipt", ocr)):
        monkeypatch.setattr(f"cogs.society.transactions.{name}", fake)
    monkeypatch.setattr("cogs.society.grant.download_file_from_drive", download)
    return d


@pytest.fixture
async def ready(soc):
    """The society doc exists (any earlier set_budget/create_portfolio/prepare_event makes it)."""
    await database.society.update_by_id(soc.guild.id, SocietyConfig(_id=soc.guild.id), upsert=True)
    return soc


async def society(soc) -> SocietyConfig:
    s = await database.society.get_by_id(soc.guild.id)
    assert s is not None
    return s


async def add(soc, **kwargs) -> Transaction:
    t = Transaction(**kwargs)
    assert await database.society.add_transaction(soc.guild.id, t) is None
    return t


def cog(soc) -> Transactions:
    # one cog per bot, it registers its context menu on the bot's tree
    if not hasattr(soc, "cog"):
        soc.cog = Transactions(soc.bot)
    return soc.cog


# ---------- permissions ----------

async def test_accounting_and_exec_commands_deny_plain_members(ready):
    soc = ready
    denied = itx(soc, soc.member)
    await invoke(cog(soc).add_expense, denied, receipt(), "Other", claim=True)
    assert "CLAIMS permission" in denied.text()
    with pytest.raises(PermissionError):
        await invoke(cog(soc).expense_menu, itx(soc, soc.member), SimpleNamespace(attachments=[receipt()]))
    with pytest.raises(PermissionError):
        await invoke(cog(soc).create_portfolio, itx(soc, soc.member), portfolio="music")
    for command in (Grant(soc.bot).asset_grant, Grant(soc.bot).withdraw_asset_grant, Grant(soc.bot).list_asset_grants):
        with pytest.raises(PermissionError):
            await invoke(command, itx(soc, soc.member), transaction_id="x")
    assert (await society(soc)).transactions == {}


# ---------- add_expense / context menu ----------

async def test_add_expense_confirm_saves_ocr_transaction(ready, drive):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Food/Non-Alcoholic Drinks")
    assert "Receipt has been added" in i.text()
    assert "Pizza x 3 (Cost: 15.30)" in i.text()
    s = await society(soc)
    [t] = [s.transactions[tid] for tid in s.ledger_transactions]
    assert (t.amount, t.gst_amount, t.date, t.category, t.type, t.receipt_id) == (
        Decimal("45.90"), Decimal("4.17"), TODAY, "Food/Non-Alcoholic Drinks", "DR", "file-1")
    assert s.receipt_transaction_lookup == {"file-1": t.id}


async def test_add_expense_rejects_non_image(ready, drive):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt("application/pdf"), "Other")
    assert "Receipt must be an image." in i.text()
    heic = itx(soc)
    await invoke(cog(soc).add_expense, heic, receipt("image/heic"), "Other")
    assert "HEIC" in heic.text()
    assert drive.uploaded == []


async def test_add_expense_needs_prepared_event_and_existing_portfolio(ready, drive):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other", event_id="42")
    assert "/event prepare 42" in i.text()
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other", portfolio="music")
    assert "/transactions portfolio create music" in i.text()
    assert drive.uploaded == []


async def test_add_expense_ocr_down_falls_back_to_manual_entry(ready, drive):
    soc = ready
    drive.ocr = ReceiptOCRError("503 Service Unavailable")
    i = itx(soc, press=["Edit", "Confirm"], modal_values={"Cost (AUD)": "50.00", "Description": "Pizza night",
                                                          "Category": "Equipment"})
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "enter the details manually" in i.text()
    [t] = (await society(soc)).transactions.values()
    assert (t.amount, t.description, t.date) == (Decimal("50.00"), "Pizza night", TODAY)


async def test_add_expense_rejects_multiple_receipts(ready, drive):
    soc = ready
    drive.ocr = [OCR_RESULT, OCR_RESULT]
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "only support one receipt" in i.text()
    assert (await society(soc)).transactions == {}


async def test_add_expense_garbage_ocr_falls_back_to_today_and_zero(ready, drive):
    soc = ready
    drive.ocr = {"transaction_date": "smudge", "total_amount": "n/a", "gst_amount": None, "line_items": None}
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    [t] = (await society(soc)).transactions.values()
    assert (t.amount, t.gst_amount, t.date, t.description) == (Decimal("0"), Decimal("0"), TODAY, "No description")


async def test_add_expense_ocr_without_date_falls_back_to_today(ready, drive):
    soc = ready
    drive.ocr = {"total_amount": "12"}  # model leaves out fields it cant read
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "Receipt has been added" in i.text()
    [t] = (await society(soc)).transactions.values()
    assert (t.amount, t.date) == (Decimal("12.00"), TODAY)


async def test_add_expense_edit_then_confirm_saves_edited_values(ready, drive):
    soc = ready
    i = itx(soc, press=["Edit", "Confirm"], modal_values={"Cost (AUD)": "50.00", "Description": "Pizza night",
                                                          "Category": "Equipment"})
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    [t] = (await society(soc)).transactions.values()
    assert (t.amount, t.description, t.category, t.person, t.receipt_id) == (
        Decimal("50.00"), "Pizza night", "Equipment", None, "file-1")


async def test_add_expense_cancel_saves_nothing(ready, drive):
    soc = ready
    i = itx(soc, press=["Cancel"])
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "Receipts not added" in i.text()
    assert drive.uploaded == [] and (await society(soc)).transactions == {}


async def test_add_expense_db_rejection_deletes_uploaded_receipt(ready, drive):
    soc = ready
    drive.ocr = {**OCR_RESULT, "transaction_date": "01/01/2099"}
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "Transaction date is in the future." in i.text()
    assert drive.deleted == ["file-1"]
    assert (await society(soc)).transactions == {}


async def test_add_expense_into_prepared_event_and_portfolio(ready, drive):
    soc = ready
    await database.society.prepare_event(soc.guild.id, "42", None)
    await database.society.create_portfolio(soc.guild.id, "music")
    await invoke(cog(soc).add_expense, itx(soc), receipt(), "Other", event_id="42", portfolio="music")
    s = await society(soc)
    [tid] = s.event_transactions["42"]
    assert s.ledger_transactions == [] and s.portfolio_transactions["music"] == []  # only once committed
    assert s.receipts_lookup["42"] == ["file-1"] and s.transactions[tid].portfolio == "music"


async def test_claims_permission_can_only_claim(ready, drive):
    soc = ready
    await grant(soc.guild, soc.member_role, Permission.CLAIMS)
    i = itx(soc, soc.member)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "CLAIMS permission" in i.text() and (await society(soc)).transactions == {}


async def test_claim_pdf_skips_ocr_and_is_entered_by_hand(ready, drive, monkeypatch):
    soc = ready
    await grant(soc.guild, soc.member_role, Permission.CLAIMS)
    await database.bank_accounts.update_by_id(soc.member.id, BankAccount(
        _id=soc.member.id, account_name="Cy", bsb="123-456", account_number="12345678"), upsert=True)

    async def upload(*_args):
        return "claim-file"
    monkeypatch.setattr("cogs.society.claims.upload_file_to_drive", upload)
    drive.ocr = ReceiptOCRError("must not be called, images only")
    i = itx(soc, soc.member, press=["Edit", "Confirm"], modal_values={"Cost (AUD)": "50.00", "Supplier": "Officeworks"})
    await invoke(cog(soc).add_expense, i, receipt("application/pdf"), "Other", claim=True)
    assert "enter the details manually" in i.text() and "Submitted: $50.00" in i.text()
    [c] = await database.claims.get_all()
    assert (c.amount, c.supplier, c.receipt_id, c.claimant_name) == (Decimal("50.00"), "Officeworks", "claim-file", "Cy")
    assert (await society(soc)).transactions == {}  # only recorded once paid


async def test_add_expense_shows_id_and_asset_grant_hint_only_without_event(ready, drive):
    soc = ready
    await database.society.prepare_event(soc.guild.id, "42", None)
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other", event_id="42")
    [tid] = (await society(soc)).event_transactions["42"]
    assert f"Transaction ID: `{tid}`" in i.text() and "/grant asset" not in i.text()
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    [tid] = (await society(soc)).ledger_transactions
    assert f"Transaction ID: `{tid}`" in i.text() and "/grant asset" in i.text()


async def test_context_menu_needs_an_image_attachment(ready, drive):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).expense_menu, i, SimpleNamespace(attachments=[receipt("text/plain")]))
    assert "That message has no receipt image." in i.text()
    assert drive.uploaded == []


async def test_context_menu_adds_expense_as_other(ready, drive):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).expense_menu, i, SimpleNamespace(attachments=[receipt("text/plain"), receipt()]))
    assert "Receipt has been added" in i.text()
    [t] = (await society(soc)).transactions.values()
    assert (t.category, t.amount, t.receipt_id) == ("Other", Decimal("45.90"), "file-1")


# ---------- sync_rubric_tickets ----------

def tickets(monkeypatch, result):
    async def fetch(_session, _society, _event):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr("cogs.society.transactions.fetch_event_tickets", fetch)


@pytest.fixture
async def rubric(ready):
    await database.rubrics.update_by_id(ready.guild.id, RubricConfig(_id=ready.guild.id, session_id="s", society_id="1"),
                                        upsert=True)
    await database.society.prepare_event(ready.guild.id, "42", None)
    return ready


async def test_sync_rubric_tickets_needs_rubric(ready):
    i = itx(ready)
    await invoke(cog(ready).sync_rubric_tickets, i, event_id="42")
    assert "Please setup rubric first" in i.text()


async def test_sync_rubric_tickets_needs_prepared_event(rubric):
    i = itx(rubric)
    await invoke(cog(rubric).sync_rubric_tickets, i, event_id="7")
    assert "/event prepare 7" in i.text()


async def test_sync_rubric_tickets_rubric_failure(rubric, monkeypatch):
    tickets(monkeypatch, RubricAPIError("down"))
    i = itx(rubric)
    await invoke(cog(rubric).sync_rubric_tickets, i, event_id="42")
    assert "Couldn't fetch tickets" in i.text()


async def test_sync_rubric_tickets_nothing_paid(rubric, monkeypatch):
    tickets(monkeypatch, [SimpleNamespace(paid=False, total_bill="$10")])
    i = itx(rubric)
    await invoke(cog(rubric).sync_rubric_tickets, i, event_id="42")
    assert "No paid tickets yet" in i.text()
    assert (await society(rubric)).transactions == {}


async def test_sync_ticket_income_concurrent_adds_once(rubric, monkeypatch):
    tickets(monkeypatch, [SimpleNamespace(paid=True, total_bill="$10.00")])
    stale, config = await society(rubric), await database.rubrics.get_by_id(rubric.guild.id)
    await asyncio.gather(*(sync_ticket_income(rubric.guild.id, stale, config, "42") for _ in range(2)))
    s = await society(rubric)
    assert len(s.event_transactions["42"]) == 1 and s.rubric_ticket_transactions == {"42": s.event_transactions["42"][0]}


async def test_sync_rubric_tickets_records_then_replaces_income(rubric, monkeypatch):
    soc = rubric
    tickets(monkeypatch, [SimpleNamespace(paid=True, total_bill="$10.00"), SimpleNamespace(paid=False, total_bill="$99"),
                          SimpleNamespace(paid=True, total_bill="5")])
    i = itx(soc)
    await invoke(cog(soc).sync_rubric_tickets, i, event_id="42")
    assert "Synced 2 paid tickets: $15.00" in i.text()
    s = await society(soc)
    [tid] = s.event_transactions["42"]
    assert s.rubric_ticket_transactions == {"42": tid}
    assert (s.transactions[tid].type, s.transactions[tid].amount) == ("CR", Decimal("15.00"))

    tickets(monkeypatch, [SimpleNamespace(paid=True, total_bill="$10.00")] * 3)
    await invoke(cog(soc).sync_rubric_tickets, itx(soc), event_id="42")
    s = await society(soc)
    assert s.event_transactions["42"] == [tid]
    assert (s.transactions[tid].amount, s.transactions[tid].description) == (Decimal("30.00"), "Rubric ticket sales (3 tickets)")


# ---------- add_transaction ----------

async def test_add_transaction_on_fresh_guild_is_saved(soc):
    i = itx(soc, modal_values={"Cost (AUD)": "25"})
    await invoke(cog(soc).add_income, i)
    assert "Transaction has been added" in i.text()
    s = await database.society.get_by_id(soc.guild.id)
    assert s is not None and len(s.ledger_transactions) == 1


async def test_add_transaction_income_from_modal(ready):
    soc = ready
    i = itx(soc, modal_values={"Date": TODAY_STR, "Cost (AUD)": "$25.50", "GST (AUD)": "", "Description": "Bake sale",
                               "Category": "Sales"})
    await invoke(cog(soc).add_income, i, person=" Ann ")
    assert "Transaction has been added" in i.text()
    s = await society(soc)
    [t] = [s.transactions[tid] for tid in s.ledger_transactions]
    assert (t.type, t.amount, t.gst_amount, t.description, t.category, t.person) == (
        "CR", Decimal("25.50"), Decimal("0"), "Bake sale", "Sales", "Ann")


async def test_add_transaction_into_portfolio(ready):
    soc = ready
    await database.society.create_portfolio(soc.guild.id, "music")
    await invoke(cog(soc).add_income, itx(soc, modal_values={"Cost (AUD)": "10"}),
                 portfolio="music")
    s = await society(soc)
    assert s.portfolio_transactions["music"] == s.ledger_transactions and len(s.ledger_transactions) == 1


@pytest.mark.parametrize("values, error", [
    ({"Cost (AUD)": "lots"}, "Cost and GST must be numbers"),
    ({"Cost (AUD)": "inf"}, "Cost and GST must be numbers"),
    ({"Date": "whenever"}, "Couldn't parse date"),
    ({"Date": "01/01/2099"}, "Date cannot be in the future."),
])
async def test_add_transaction_invalid_modal_input(ready, values, error):
    i = itx(ready, modal_values=values)
    await invoke(cog(ready).add_income, i)
    assert error in i.text()
    assert (await society(ready)).transactions == {}


async def test_add_transaction_unknown_portfolio(ready):
    i = itx(ready)
    await invoke(cog(ready).add_income, i, portfolio="music")
    assert "/transactions portfolio create music" in i.text()


async def test_add_expense_partial_line_items(ready, drive):
    drive.ocr = {**OCR_RESULT, "line_items": [{"item_name": "Pizza"}]}
    i = itx(ready)
    await invoke(cog(ready).add_expense, i, receipt(), "Other")
    [t] = (await society(ready)).transactions.values()
    assert t.description == "Pizza x 1 (Cost: ?)"


# ---------- list_transactions ----------

async def test_list_transactions_empty_ledger(ready):
    i = itx(ready)
    await invoke(cog(ready).list_transactions, i)
    assert "annual income and expenditure" in i.text() and "No Results" in i.text()


async def test_list_transactions_shows_ledger_with_owing(ready):
    soc = ready
    t = await add(soc, type="CR", amount="30", description="Bake sale", person="Ann")
    i = itx(soc)
    await invoke(cog(soc).list_transactions, i)
    assert f"(ID: {t.id})" in i.text() and "Description: Bake sale" in i.text()
    assert "**Ann** owes society $30.00" in i.text()


async def test_list_transactions_by_event_portfolio_and_archive(ready):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).list_transactions, i, event_id="42")
    assert "/event prepare 42" in i.text()
    i = itx(soc)
    await invoke(cog(soc).list_transactions, i, portfolio="music")
    assert "/transactions portfolio create music" in i.text()

    await database.society.create_portfolio(soc.guild.id, "music")
    t = await add(soc, type="CR", amount="1", portfolio="music")
    i = itx(soc)
    await invoke(cog(soc).list_transactions, i, portfolio="music")
    assert "portfolio music" in i.text() and t.id in i.text() and "Portfolio: music" not in i.text()

    i = itx(soc)
    await invoke(cog(soc).list_transactions, i, archive=2001)
    assert "Archive for year 2001 not found" in i.text()


# ---------- edit_transaction / delete_transaction ----------

async def test_edit_transaction_not_found(ready):
    i = itx(ready)
    await invoke(cog(ready).edit_transaction, i, transaction_id="nope")
    assert "Transaction not found" in i.text()


async def test_edit_transaction_saves_modal_and_person(ready):
    soc = ready
    t = await add(soc, type="CR", amount="10", description="Old", category="Sales")
    i = itx(soc, modal_values={"Cost (AUD)": "12.5", "Description": "New"})
    await invoke(cog(soc).edit_transaction, i, transaction_id=t.id, person="Bo")
    assert "Transaction has been edited." in i.text()
    edited = (await society(soc)).transactions[t.id]
    assert (edited.amount, edited.description, edited.category, edited.person) == (Decimal("12.50"), "New", "Sales", "Bo")


async def test_edit_transaction_clear_person(ready):
    soc = ready
    t = await add(soc, type="CR", amount="10", person="Ann")
    await invoke(cog(soc).edit_transaction, itx(soc), transaction_id=t.id, clear_person=True)
    assert (await society(soc)).transactions[t.id].person is None


async def test_edit_transaction_invalid_input_changes_nothing(ready):
    soc = ready
    t = await add(soc, type="CR", amount="10")
    i = itx(soc, modal_values={"Cost (AUD)": "ten"})
    await invoke(cog(soc).edit_transaction, i, transaction_id=t.id)
    assert "Cost and GST must be numbers" in i.text()
    assert (await society(soc)).transactions[t.id].amount == Decimal("10.00")


async def test_delete_transaction_not_found(ready):
    i = itx(ready)
    await invoke(cog(ready).delete_transaction, i, transaction_id="nope")
    assert "Transaction not found." in i.text()


async def test_add_expense_list_then_delete_removes_receipt(ready, drive):
    soc = ready
    await invoke(cog(soc).add_expense, itx(soc), receipt(), "Equipment")
    [tid] = (await society(soc)).ledger_transactions
    listed = itx(soc)
    await invoke(cog(soc).list_transactions, listed)
    assert tid in listed.text() and "Category: Equipment" in listed.text()

    i = itx(soc)
    await invoke(cog(soc).delete_transaction, i, transaction_id=tid)
    assert "Transaction has been deleted." in i.text()
    assert drive.deleted == ["file-1"]
    s = await society(soc)
    assert s.transactions == {} and s.ledger_transactions == [] and s.receipt_transaction_lookup == {}


# ---------- list_owing / settle_owing ----------

async def test_list_owing_nobody(ready):
    soc = ready
    await add(soc, type="CR", amount="10")
    i = itx(soc)
    await invoke(cog(soc).list_owing, i)
    assert "Nobody owes anything." in i.text()


async def test_list_owing_then_settle(ready):
    soc = ready
    await add(soc, type="DR", amount="40", receipt_id="r1", person="Ann")
    await add(soc, type="CR", amount="15", person="ann")
    await add(soc, type="CR", amount="20", person="Bo")
    i = itx(soc)
    await invoke(cog(soc).list_owing, i)
    assert "Society owes **Ann** $25.00" in i.text() and "**Bo** owes society $20.00" in i.text()

    i = itx(soc)
    await invoke(cog(soc).settle_owing, i, person=" ANN ")
    assert "Settled 2 transactions." in i.text() and "Society owes **Ann** $25.00" in i.text()
    s = await society(soc)
    assert sorted(t.settled for t in s.transactions.values()) == [False, True, True]

    i = itx(soc)
    await invoke(cog(soc).list_owing, i)
    assert "Ann" not in i.text() and "**Bo** owes society $20.00" in i.text()


async def test_settle_owing_skips_uncommitted_event(ready):
    soc = ready
    await database.society.prepare_event(soc.guild.id, "42", None)
    pending = await add(soc, type="CR", amount="5", person="Ann", event_id="42")
    i = itx(soc)
    await invoke(cog(soc).settle_owing, i, person="Ann")
    assert "No unsettled transactions found for Ann." in i.text()
    assert not (await society(soc)).transactions[pending.id].settled


async def test_settle_owing_unknown_person(ready):
    i = itx(ready)
    await invoke(cog(ready).settle_owing, i, person="Zed")
    assert "No unsettled transactions found for Zed." in i.text()


async def test_list_owing_for_event_needs_prepare_and_commit(ready):
    soc = ready
    i = itx(soc)
    await invoke(cog(soc).list_owing, i, event_id="42")
    assert "/event prepare 42" in i.text()

    await database.society.prepare_event(soc.guild.id, "42", None)
    await add(soc, type="CR", amount="12", event_id="42", person="Ann")
    i = itx(soc)
    await invoke(cog(soc).list_owing, i, event_id="42")
    assert "/event commit 42" in i.text()

    await database.society.commit_events_to_ledger(soc.guild.id, "42")
    i = itx(soc)
    await invoke(cog(soc).list_owing, i, event_id="42")
    assert "Owing for event 42" in i.text() and "**Ann** owes society $12.00" in i.text()


# ---------- bulk_edit ----------

async def test_bulk_edit_no_transactions(ready):
    i = itx(ready)
    await invoke(cog(ready).bulk_edit, i)
    assert "No transactions to edit." in i.text()


async def test_bulk_edit_saves_uncommented_lines(ready):
    soc = ready
    a = await add(soc, type="CR", amount="10", category="Sales", description="a")
    b = await add(soc, type="CR", amount="20", category="Sales", description="b")
    i = itx(soc, modal_values={"Uncomment lines to edit": f"2 | {TODAY_STR} | 99 | 9 | Sponsorship | Bo | big one"})
    await invoke(cog(soc).bulk_edit, i)
    assert "1 transactions have been edited." in i.text()
    s = await society(soc)
    assert s.transactions[a.id].amount == Decimal("10.00")
    edited = s.transactions[b.id]
    assert (edited.amount, edited.gst_amount, edited.category, edited.person, edited.description) == (
        Decimal("99.00"), Decimal("9.00"), "Sponsorship", "Bo", "big one")


async def test_bulk_edit_untouched_text_changes_nothing(ready):
    soc = ready
    await add(soc, type="CR", amount="10")
    i = itx(soc)
    await invoke(cog(soc).bulk_edit, i)
    assert "No lines were uncommented" in i.text()


async def test_bulk_edit_errors_attach_edits_and_save_nothing(ready):
    soc = ready
    t = await add(soc, type="CR", amount="10")
    i = itx(soc, modal_values={"Uncomment lines to edit": "1 | garbage"})
    await invoke(cog(soc).bulk_edit, i)
    assert "Nothing was saved" in i.text() and "Line 1" in i.text()
    assert [f.filename for f in i.files()] == ["bulk_edit.txt"]
    assert (await society(soc)).transactions[t.id].amount == Decimal("10.00")


async def test_bulk_edit_needs_prepared_event(ready):
    i = itx(ready)
    await invoke(cog(ready).bulk_edit, i, event_id="42")
    assert "/event prepare 42" in i.text()


# ---------- archives, seeded straight into the db since the fy rollover isnt driven by a command ----------

@pytest.fixture
async def archived(soc):
    old = Transaction(type="DR", amount="70", date=date(2025, 6, 1), receipt_id="old-r", portfolio="music")
    await database.society.update_by_id(soc.guild.id, SocietyConfig(
        _id=soc.guild.id, transactions={old.id: old}, archive_transactions={"2025": [old.id]},
        archive_portfolio_transactions={"2025": {"music": [old.id]}},
        receipt_transaction_lookup={"old-r": old.id}, receipts_lookup={"music": ["old-r"]}), upsert=True)
    soc.old = old
    return soc


async def test_list_archives(archived):
    i = itx(archived)
    await invoke(cog(archived).list_archives, i)
    assert "2025" in i.text() and "**1** transactions\n**Portfolios**: music" in i.text()


async def test_list_transactions_archive_portfolio(archived):
    i = itx(archived)
    await invoke(cog(archived).list_transactions, i, portfolio="music", archive=2025)
    assert archived.old.id in i.text()


async def test_delete_transaction_refuses_archived(archived):
    i = itx(archived)
    await invoke(cog(archived).delete_transaction, i, transaction_id=archived.old.id)
    assert "Only this financial year's transactions can be deleted." in i.text()
    assert archived.old.id in (await society(archived)).transactions


async def test_cull_transactions(archived, drive):
    soc = archived
    i = itx(soc)
    await invoke(cog(soc).cull_transactions, i, archive=2001)
    assert "Archive for year 2001 could not be found" in i.text()

    i = itx(soc, press=["Cancel"])
    await invoke(cog(soc).cull_transactions, i, archive=2025)
    assert "Cull cancelled" in i.text() and (await society(soc)).archive_transactions != {}

    i = itx(soc)
    await invoke(cog(soc).cull_transactions, i, archive=2025, portfolio="music")
    assert "Its transactions stay in the archive" in i.text() and "its transactions were kept" in i.text()
    s = await society(soc)
    assert s.archive_portfolio_transactions["2025"] == {} and soc.old.id in s.transactions
    assert drive.deleted == []

    i = itx(soc)
    await invoke(cog(soc).cull_transactions, i, archive=2025)
    s = await society(soc)
    assert s.archive_transactions == {} and s.transactions == {}
    assert s.receipt_transaction_lookup == {} and s.receipts_lookup == {"music": []} and drive.deleted == ["old-r"]


async def test_cull_transactions_needs_exec(archived):
    with pytest.raises(PermissionError):
        await invoke(cog(archived).cull_transactions, itx(archived, archived.member), archive=2025)


# ---------- exports ----------

async def test_export_ie_spreadsheet_ledger(ready):
    soc = ready
    await add(soc, type="CR", amount="10")
    i = itx(soc)
    await invoke(cog(soc).export_ie_spreadsheet, i)
    [f] = i.files()
    assert f.filename == "transactions.xlsx" and f.fp.read(2) == b"PK"


async def test_export_ie_spreadsheet_scopes(archived):
    soc = archived
    for kwargs, error in (({"event_id": "42"}, "/event prepare 42"),
                          ({"archive": 2001}, "Archive for year 2001 not found"),
                          ({"archive": 2025, "portfolio": "art"}, "art archive for year 2025 not found"),
                          ({"portfolio": "art"}, "/transactions portfolio create art")):
        i = itx(soc)
        await invoke(cog(soc).export_ie_spreadsheet, i, **kwargs)
        assert error in i.text() and i.files() == []

    await database.society.prepare_event(soc.guild.id, "42", None)
    await database.society.create_portfolio(soc.guild.id, "art")
    for kwargs in ({"event_id": "42"}, {"archive": 2025}, {"archive": 2025, "portfolio": "music"}, {"portfolio": "art"}):
        i = itx(soc)
        await invoke(cog(soc).export_ie_spreadsheet, i, **kwargs)
        assert [f.filename for f in i.files()] == ["transactions.xlsx"], kwargs


async def test_export_ie_spreadsheet_receipts_option(ready, drive):
    soc = ready
    await database.society.prepare_event(soc.guild.id, "42", None)
    await add(soc, type="DR", amount="5", receipt_id="r1", event_id="42")
    await add(soc, type="DR", amount="6", receipt_id="r2", event_id="42")
    await add(soc, type="CR", amount="7", event_id="42")
    i = itx(soc)
    await invoke(cog(soc).export_ie_spreadsheet, i, event_id="42", receipts=True)
    [_, z] = i.files()
    assert z.filename == "receipts.zip" and sorted(zipfile.ZipFile(z.fp).namelist()) == ["0_r1.png", "1_r2.png"]

    i = itx(soc)  # nothing to zip
    await invoke(cog(soc).export_ie_spreadsheet, i, receipts=True)
    assert [f.filename for f in i.files()] == ["transactions.xlsx"]


async def test_export_ie_spreadsheet_too_large(ready):
    soc = ready
    await add(soc, type="DR", amount="10", receipt_id="r1")
    i = itx(soc)
    send = i.followup.send

    async def too_large(*args, **kwargs):
        if kwargs.get("files"):
            raise discord.HTTPException(SimpleNamespace(status=413, reason="Payload Too Large"), "too big")
        return await send(*args, **kwargs)
    i.followup.send = too_large  # type: ignore[method-assign]
    await invoke(cog(soc).export_ie_spreadsheet, i, receipts=True)
    assert "Export is too large" in i.text()


# ---------- portfolios ----------

async def test_portfolio_create_list_delete(soc):
    c = cog(soc)
    i = itx(soc)
    await invoke(c.create_portfolio, i, portfolio="music")
    assert "Portfolio music has been created" in i.text()
    i = itx(soc)
    await invoke(c.create_portfolio, i, portfolio="music")
    assert "Portfolio music already exists" in i.text()

    t = await add(soc, type="CR", amount="3", portfolio="music")
    i = itx(soc)
    await invoke(c.list_portfolios, i)
    assert "music" in i.text() and "**1** transactions" in i.text()

    i = itx(soc)
    await invoke(c.delete_portfolio, i, portfolio="music")
    assert "Portfolio music has been deleted" in i.text()
    s = await society(soc)
    assert s.portfolio_transactions == {} and s.transactions[t.id].portfolio is None

    i = itx(soc)
    await invoke(c.delete_portfolio, i, portfolio="music")
    assert "Portfolio music does not exist" in i.text()


async def test_delete_portfolio_clears_uncommitted_event_transactions(ready):
    soc = ready
    await database.society.create_portfolio(soc.guild.id, "music")
    await database.society.prepare_event(soc.guild.id, "42", None)
    t = await add(soc, type="CR", amount="3", portfolio="music", event_id="42")
    assert await database.society.delete_portfolio(soc.guild.id, "music") is None
    await database.society.commit_events_to_ledger(soc.guild.id, "42")
    s = await society(soc)
    assert s.portfolio_transactions == {} and s.transactions[t.id].portfolio is None


async def test_list_portfolios_empty(soc):
    i = itx(soc)
    await invoke(cog(soc).list_portfolios, i)
    assert "No Results" in i.text()


# ---------- budgets / report / grant budget ----------

async def test_budget_without_anything(soc):
    i = itx(soc)
    await invoke(cog(soc).budget, i)
    assert "No budget or spending for" in i.text()


async def test_set_budget_then_budget_with_pending_claim(soc):
    c = cog(soc)
    i = itx(soc)
    await invoke(c.set_budget, i, category="Equipment", amount=100.0)
    assert "Budget for Equipment set to $100.00." in i.text()
    fy = (await society(soc)).financial_year
    assert (await society(soc)).budgets == {str(fy): {"Equipment": "100.00"}}

    await add(soc, type="DR", amount="50", category="Equipment", receipt_id="r1")
    await database.claims.insert(Claim(guild_id=soc.guild.id, submitter_id=soc.member.id, amount="20", supplier="s",
                                       description="d", expense_date=TODAY, category="Equipment", receipt_id="r2"))
    i = itx(soc)
    await invoke(c.budget, i)
    assert "Spent $50.00 (+$20.00 pending claims) of $100.00 (70%), $30.00 left" in i.text()
    assert "Total: $70.00 of $100.00 budgeted" in i.text()

    await invoke(c.set_budget, itx(soc), category="Equipment", amount=0.0)
    assert (await society(soc)).budgets == {str(fy): {}}


async def test_report_nothing_recorded(soc):
    i = itx(soc)
    await invoke(cog(soc).report, i)
    assert "Nothing recorded for FY" in i.text()


async def test_report_attaches_charts_and_sheet(ready):
    soc = ready
    await database.society.set_budget(soc.guild.id, (await society(soc)).financial_year, "Equipment", Decimal("100"))
    await add(soc, type="CR", amount="100", category="Sales")
    await add(soc, type="DR", amount="40", category="Equipment", receipt_id="r1")
    i = itx(soc)
    await invoke(cog(soc).report, i)
    fy = (await society(soc)).financial_year
    assert [f.filename for f in i.files()] == ["1-monthly.png", "2-income.png", "3-expenses.png", "4-budget.png",
                                               f"treasurer-report-FY{fy}.xlsx"]
    assert "**Income** $100.00" in i.text() and "**Net** +$60.00" in i.text()


async def test_grant_budget_needs_rubric(soc):
    i = itx(soc)
    await invoke(Grant(soc.bot).grant_budget, i)
    assert "/rubric setup" in i.text()


async def test_grant_budget_summary(ready, monkeypatch):
    soc = ready
    async def member_count(_session, _society):
        return 150
    monkeypatch.setattr("utils.society.portal.fetch_membership_count", member_count)
    await database.rubrics.update_by_id(soc.guild.id, RubricConfig(_id=soc.guild.id, session_id="s", society_id="1"),
                                        upsert=True)
    await add(soc, type="DR", amount="40", receipt_id="r1")
    i = itx(soc)
    await invoke(Grant(soc.bot).grant_budget, i)
    assert "Arc grant budget" in i.text() and "150 active members on Rubric" in i.text()
    assert "$40.00" in i.text()


# ---------- asset grants ----------

@pytest.fixture
async def asset_ready(ready, monkeypatch):
    """A rubric login, an exec with saved contact details, and rubric's form/upload calls recorded instead of sent."""
    from database import ExecDetails
    await database.rubrics.insert(RubricConfig(_id=ready.guild.id, session_id="sess", society_id="soc"))
    await database.exec_details.insert(ExecDetails(_id=ready.exec.id, full_name="Exec Person", zid="z1111111",
                                                   phone="0400000000"))
    r = SimpleNamespace(submitted=[], rescinded=[], statuses={}, fail=False)

    async def upload(data, filename):
        return f"https://files/{filename}"

    async def submit(session_id, society_id, form_id, answers):
        if r.fail:
            raise RubricAPIError("Rubric is down")
        r.submitted.append((form_id, answers))
        return f"asset-uuid-{len(r.submitted)}"

    async def submissions(session_id, society_id):
        return [{"uuid": u, "status": s, "allowRescindSubmission": True} for u, s in r.statuses.items()]

    async def rescind(session_id, society_id, uuid):
        r.rescinded.append(uuid)

    monkeypatch.setattr("cogs.society.grant.upload_file", upload)
    monkeypatch.setattr("cogs.society.grant.submit_form", submit)
    monkeypatch.setattr("utils.society.grant_submissions.fetch_form_submissions", submissions)
    monkeypatch.setattr("utils.society.grant_submissions.rescind_submission", rescind)
    return r


async def apply_asset(soc, transaction_id, **kwargs):
    i = itx(soc)
    typed = dict(category="Equipment", description="Speaker for events", quantity=1,
                 long_term_aims="Every event needs sound") | kwargs
    i.modal_values = {k: str(v) for k, v in typed.items() if v is not None} | {"photo": receipt()}
    await invoke(Grant(soc.bot).asset_grant, i, transaction_id=transaction_id)
    return i


async def test_asset_grant_once_per_purchase_then_locked_when_approved(asset_ready, soc):
    speaker = await add(soc, type="DR", amount="330", gst_amount="30", description="JBL speaker",
                        receipt_id="rcpt-1", foreign_amount="USD 210.00")
    income = await add(soc, type="CR", amount="10")

    assert "Only expenses" in (await apply_asset(soc, income.id)).text()
    assert "long-term aims" in (await apply_asset(soc, speaker.id, long_term_aims=None)).text()
    assert asset_ready.submitted == []

    assert "Asset grant submitted to Arc (`asset-uuid-1`)" in (await apply_asset(soc, speaker.id)).text()
    [(form_id, answers)] = asset_ready.submitted
    assert form_id == 5419
    assert (answers["47102"], answers["47105"], answers["44721"], answers["44722"]) == ("Equipment", "330.00", "30.00", "Yes")
    assert answers["44723"] == "USD 210.00 was charged as $330.00 AUD"
    assert answers["44727"][0]["value"] == "JBL speaker" and answers["44727"][1]["value"] == "https://files/rcpt-1.png"
    assert (answers["44706"], answers["44720"]) == ("Exec Person", "Every event needs sound")
    assert (await society(soc)).asset_grants[speaker.id].uuid == "asset-uuid-1"

    # once per purchase, and its receipt cant be deleted out from under it
    assert "Already applied" in (await apply_asset(soc, speaker.id)).text() and len(asset_ready.submitted) == 1
    i = itx(soc)
    await invoke(cog(soc).delete_transaction, i, transaction_id=speaker.id)
    assert f"withdraw_asset {speaker.id}" in i.text()

    asset_ready.statuses["asset-uuid-1"] = "approved"
    i = itx(soc)
    await invoke(Grant(soc.bot).list_asset_grants, i)
    assert "JBL speaker" in i.text() and "Approved" in i.text()
    i = itx(soc)
    await invoke(Grant(soc.bot).withdraw_asset_grant, i, transaction_id=speaker.id)
    assert "can't be reversed" in i.text() and asset_ready.rescinded == []


async def test_asset_grant_withdraw_pending_and_failed_submit(asset_ready, soc):
    merch = await add(soc, type="DR", amount="200", description="Club shirts", receipt_id="rcpt-2")
    asset_ready.fail = True
    assert "Not submitted: Rubric is down" in (await apply_asset(soc, merch.id, category="Merchandise",
                                                                  long_term_aims=None, sale_price=15)).text()
    assert (await society(soc)).asset_grants == {}

    asset_ready.fail = False
    await apply_asset(soc, merch.id, category="Merchandise", long_term_aims=None, sale_price=15)
    answers = asset_ready.submitted[-1][1]
    assert (answers["44719"], answers["44722"]) == ("15.00", "No") and "44720" not in answers

    asset_ready.statuses["asset-uuid-1"] = "submitted"
    i = itx(soc)
    await invoke(Grant(soc.bot).withdraw_asset_grant, i, transaction_id=merch.id)
    assert "Asset grant withdrawn" in i.text() and asset_ready.rescinded == ["asset-uuid-1"]
    assert (await society(soc)).asset_grants == {}


async def test_old_expense_outside_an_event_keeps_no_receipt(ready, drive):
    soc = ready
    drive.ocr = {**OCR_RESULT, "transaction_date": (sydney_today() - timedelta(days=45)).strftime("%d/%m/%Y")}
    i = itx(soc)
    await invoke(cog(soc).add_expense, i, receipt(), "Other")
    assert "receipt wasn't kept" in i.text() and drive.uploaded == []
    [t] = (await society(soc)).transactions.values()
    assert t.receipt_id is None
