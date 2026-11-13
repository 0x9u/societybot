"""Arc's 30-day grant deadlines: locked events, the daily clean-up and receipt compression."""
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from PIL import Image

from cogs.society.event import Event
from cogs.society.housekeeping import Housekeeping
from database import Claim, Transaction, database
from tests.society.harness import FakeInteraction, invoke
from tests.society import test_society_commands as society_tests
from tests.society.test_society_commands import EVENT_DETAILS, TZ, event_details, set_up_rubric
from utils.society.receipts import _compress_receipt

# event tests' rubric and drive fakes, shared as fixtures
rubric_api, drive = society_tests.rubric_api, society_tests.drive


def ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def test_events_past_the_deadline_cant_be_prepared(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses[EVENT_DETAILS] = event_details(
        777, start=datetime.now(TZ) - timedelta(days=40), end=datetime.now(TZ) - timedelta(days=35))
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, itx, event_id="777")
    assert "can't be prepared" in itx.text()
    assert await database.society.get_by_id(soc.guild.id) is None


async def test_prepare_remembers_when_the_event_ends(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    end = datetime.now(TZ) - timedelta(days=2)
    rubric_api.responses[EVENT_DETAILS] = event_details(777, start=end - timedelta(hours=3), end=end)
    await invoke(Event(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and not society.is_stale("777")
    deadline = society.grant_deadline("777")
    assert deadline is not None and abs(deadline - (end + timedelta(days=30))) < timedelta(seconds=1)


async def test_stale_event_is_locked_then_committed_and_culled(soc, rubric_api, drive):
    await set_up_rubric(soc.guild.id)
    await database.society.prepare_event(soc.guild.id, "777", None)
    expense = Transaction(type="DR", amount=Decimal("10"), event_id="777", receipt_id="receipt-1")
    assert await database.society.add_transaction(soc.guild.id, expense) is None
    await database.society.set_event_end(soc.guild.id, "777", ago(31))

    late = Transaction(type="CR", amount=Decimal("5"), event_id="777")
    assert "locked" in (await database.society.add_transaction(soc.guild.id, late) or "")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, itx, event_id="777")
    assert "locked" in itx.text()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777", grant_category="Social Event")
    assert "without a grant" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "activity or asset grants" in itx.text() and "culled after committing" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" not in society.event_transactions and "777" not in society.event_ends
    assert expense.id in society.ledger_transactions and "receipt-1" in drive.deleted


async def test_cancelling_a_stale_commit_changes_nothing(soc, rubric_api, drive):
    await database.society.prepare_event(soc.guild.id, "777", None)
    await database.society.set_event_end(soc.guild.id, "777", ago(31))
    itx = FakeInteraction(soc.bot, soc.exec, press=["Cancel"])
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "nothing was committed" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" in society.event_transactions and society.committed_events == []


def claim(soc, days_old: float, status: str = "PENDING_APPROVAL") -> Claim:
    return Claim(guild_id=soc.guild.id, submitter_id=soc.member.id, amount=Decimal("12"), supplier="Coles",
                 description="Snacks", expense_date=datetime.now(TZ).date(), category="Other",
                 receipt_id=f"receipt-{days_old}-{status}", status=status, created_at=ago(days_old))  # type: ignore[arg-type]


async def test_sweep_closes_forgotten_claims_and_reminds_about_unpaid(soc, monkeypatch):
    deleted = []

    async def delete(file_id):
        deleted.append(file_id)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", delete)
    forgotten, unpaid, fresh = claim(soc, 61), claim(soc, 61, "REIMBURSEMENT_PENDING"), claim(soc, 3)
    for c in (forgotten, unpaid, fresh):
        await database.claims.insert(c)
    await database.society.create_portfolio(soc.guild.id, "music")  # sweeps run per society document
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None

    lines = await Housekeeping(soc.bot).sweep(society, digest=False)
    assert (await database.claims.get(soc.guild.id, forgotten.id)).status == "REJECTED"  # type: ignore[union-attr]
    assert (await database.claims.get(soc.guild.id, unpaid.id)).status == "REIMBURSEMENT_PENDING"  # type: ignore[union-attr]
    assert deleted == [forgotten.receipt_id] and "wasn't looked at within 60 days" in (soc.member.dms[-1].embed.description or "")
    assert any(forgotten.id in line for line in lines) and any(unpaid.id in line and "pay it" in line for line in lines)
    assert not any(fresh.id in line for line in lines)


async def test_sweep_drops_receipts_once_the_asset_grant_window_closes(soc, monkeypatch):
    deleted = []

    async def delete(file_id):
        deleted.append(file_id)
    monkeypatch.setattr("cogs.society.claims.delete_file_from_drive", delete)
    await database.society.create_portfolio(soc.guild.id, "music")
    today = datetime.now(TZ).date()
    old = Transaction(type="DR", amount=Decimal("5"), portfolio="music", receipt_id="old", date=today - timedelta(days=40))
    recent = Transaction(type="DR", amount=Decimal("5"), portfolio="music", receipt_id="recent", date=today - timedelta(days=5))
    for t in (old, recent):
        assert await database.society.add_transaction(soc.guild.id, t, allow_past_fy=True) is None
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None

    await Housekeeping(soc.bot).sweep(society, digest=False)
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and deleted == ["old"]
    assert society.transactions[old.id].receipt_id is None and society.transactions[recent.id].receipt_id == "recent"
    assert society.receipts_lookup["music"] == ["recent"] and "old" not in society.receipt_transaction_lookup


async def test_sweep_lists_events_to_commit_or_cull(soc):
    for event_id, ended in (("1", 31), ("2", 25), ("3", 1)):
        await database.society.prepare_event(soc.guild.id, event_id, None)
        await database.society.set_event_end(soc.guild.id, event_id, ago(ended))
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    lines = Housekeeping.event_lines(society)
    assert any("Event 1 is past its grant deadline" in line for line in lines)
    assert any("Event 2's activity grant closes" in line for line in lines)
    assert not any("Event 3" in line for line in lines)


def test_receipts_are_compressed_but_pdfs_are_kept():
    photo = io.BytesIO()
    Image.effect_noise((3000, 4000), 60).convert("RGB").save(photo, "PNG")
    data, name, mimetype = _compress_receipt(photo.getvalue(), "IMG_1.png", "image/png")
    assert (name, mimetype) == ("IMG_1.jpg", "image/jpeg") and len(data) < len(photo.getvalue()) / 5
    assert max(Image.open(io.BytesIO(data)).size) == 1600
    assert _compress_receipt(b"%PDF-1.4", "r.pdf", "application/pdf") == (b"%PDF-1.4", "r.pdf", "application/pdf")
    assert _compress_receipt(b"not an image", "r.png", "image/png") == (b"not an image", "r.png", "image/png")


def test_small_receipts_arc_wont_take_still_become_jpeg():
    def tiny(fmt):
        out = io.BytesIO()
        Image.new("RGB", (1, 1)).save(out, fmt)
        return out.getvalue()
    _, name, mimetype = _compress_receipt(tiny("WEBP"), "r.webp", "image/webp")
    assert (name, mimetype) == ("r.jpg", "image/jpeg")
    png = tiny("PNG")
    assert _compress_receipt(png, "r.PNG", "image/png") == (png, "r.PNG", "image/png")
