"""End to end tests for /society commands: event listing and the event accounting lifecycle
(prepare_event -> transactions on the event -> commit_event to the ledger -> cull_event) on a real database."""
import io
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from cogs.society.society import Society, event_stage
from database import database, Transaction, VerifiedUser
from database.society import GrantSubmission
from tests.society.harness import FakeInteraction, invoke
from tests.society.test_rubric_commands import FakeRubric, set_up_rubric
from utils.permissions import PermissionError
from utils.society.google import GoogleHttpError
from utils.society.society import recent_event_ids

EVENT_DETAILS = "https://appserver.getqpay.com:9090/AppServerSwapnil/event/details"
TZ = ZoneInfo("Australia/Sydney")


@pytest.fixture
def rubric_api(monkeypatch) -> FakeRubric:
    fake = FakeRubric()
    monkeypatch.setattr("utils.society.rubric.aiohttp", fake)
    return fake


@pytest.fixture
def drive(monkeypatch):
    """Google drive/forms fakes. `drive.deleted` collects deleted file ids, `drive.responses` the form answers."""
    class Drive:
        deleted: list[str] = []
        responses: list[dict[str, str]] = []

    async def delete(file_id):
        Drive.deleted.append(file_id)

    async def download(file_id):
        return io.BytesIO(b"%PDF receipt"), f"{file_id}.pdf"

    async def form_responses(_form_id):
        return [dict(r) for r in Drive.responses]

    Drive.deleted, Drive.responses = [], []
    monkeypatch.setattr("cogs.society.society.delete_file_from_drive", delete)
    monkeypatch.setattr("cogs.society.society.download_file_from_drive", download)
    monkeypatch.setattr("utils.society.society.fetch_form_responses", form_responses)
    return Drive


def rubric_time(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def event_details(event_id: int, start: datetime | None = None, end: datetime | None = None, society_id: int = 42,
                  with_end: bool = True) -> dict:
    start = start or datetime.now(TZ) + timedelta(days=7)
    details = {"eventId": event_id, "eventName": "Games Night", "eventDescription": "<p>Board <b>games</b></p>",
               "logoUrl": "https://rubric/logo.png", "eventTime": rubric_time(start), "eventAddress": "Library",
               "societyId": society_id}
    if with_end:
        details["eventEndTime"] = rubric_time(end or start + timedelta(hours=3))
    return {"eventDetails": details}


def track_event_deletes(guild) -> list[int]:
    # harness gap: FakeGuild's scheduled events have no delete()
    deleted: list[int] = []
    create = guild.create_scheduled_event

    async def create_with_delete(**kwargs):
        event = await create(**kwargs)

        async def delete():
            deleted.append(event.id)
            guild.scheduled_events.pop(event.id, None)
        event.delete = delete
        return event
    guild.create_scheduled_event = create_with_delete
    return deleted


# --- permissions ---

async def test_society_commands_need_their_permission(soc):
    cog = Society(soc.bot)
    with pytest.raises(PermissionError):
        await invoke(cog.prepare_event, FakeInteraction(soc.bot, soc.member), event_id="1")
    with pytest.raises(PermissionError):
        await invoke(cog.commit_event, FakeInteraction(soc.bot, soc.member), event_id="1")
    assert await database.society.get_by_id(soc.guild.id) is None


async def test_commands_need_rubric_set_up(soc, rubric_api):
    cog = Society(soc.bot)
    for command, kwargs in [(cog.list_events, {}), (cog.prepare_event, dict(event_id="1"))]:
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(command, itx, **kwargs)
        assert "Please setup rubric first" in itx.text()
    assert rubric_api.calls == []


# --- list_events ---

async def test_list_events_shows_status(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses["getSocietyPortalTicketingHomePage"] = {"eventdetails": {
        "2026": [
            {"sortindex": 1, "eventid": 100, "eventTime": "2026-12-01 18:00:00", "eventname": "Games Night",
             "private": False, "totalpaid": 3, "totalrev": "$30", "purchaseurl": "https://rubric/e/100"},
            {"sortindex": 2, "eventid": 200, "eventTime": "2026-12-02 18:00:00", "eventname": "Trivia",
             "private": False, "totalpaid": 0, "totalrev": "$0", "purchaseurl": None}],
        "recurringEvents": [{"eventid": 300, "eventTime": "2026-12-03 12:00:00", "eventname": "Weekly Lunch"}]}}
    await database.society.prepare_event(soc.guild.id, "200", None)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).list_events, itx)
    text = itx.text()
    assert "Games Night - (ID: 100) - One-time\nTime: 01/12/2026 18:00\nStatus: **Uninitiated**" in text
    assert "[Rubric Event URL](https://rubric/e/100)" in text
    assert "Trivia - (ID: 200) - One-time" in text and "Status: **Prepared**" in text
    assert "Weekly Lunch - (ID: 300) - Recurring" in text


async def test_list_events_rubric_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).list_events, itx)
    assert "503" in itx.text()


async def test_list_recurring_events(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses["getRecurringEventsBySeriesId"] = {"events": [
        {"eventid": 301, "eventname": "Weekly Lunch", "eventaddress": "Quad", "totalpaid": 0, "totalScanned": 0,
         "totalrev": 0, "eventtime": "2026-12-03 12:00:00", "eventendtime": "2026-12-03 13:00:00"}]}
    cog = Society(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_events, itx, recurring_event_id="300")
    assert "Events of Recurring Event 300" in itx.text()
    assert "Weekly Lunch - (ID: 301)\nTime: 2026-12-03 12:00:00+11:00 - 2026-12-03 13:00:00+11:00" in itx.text()
    assert rubric_api.called("getRecurringEventsBySeriesId")[0]["series_id"] == 300

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_events, itx, recurring_event_id="abc")
    assert "Invalid recurring event id." in itx.text()

    rubric_api.responses["getRecurringEventsBySeriesId"] = 500
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_events, itx, recurring_event_id="300")
    assert "500" in itx.text()


# --- prepare_event ---

async def test_prepare_event_with_discord_event(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    deleted = track_event_deletes(soc.guild)
    rubric_api.responses[EVENT_DETAILS] = event_details(777)
    cog = Society(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.prepare_event, itx, event_id="777", create_discord_event=True)
    assert "Event has been prepared." in itx.text()
    [discord_event] = soc.guild.scheduled_events.values()
    assert (discord_event.name, discord_event.description, discord_event.location) == (
        "Games Night", "Board games", "Library")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    assert society.event_transactions == {"777": []} and society.receipts_lookup == {"777": []}
    assert society.discord_event_id_lookup == {"777": discord_event.id}
    assert recent_event_ids[soc.guild.id][0] == ("Games Night", "777")
    assert rubric_api.called(EVENT_DETAILS)[0]["eventId"] == "777"

    # preparing again replaces the discord event and keeps the event's transactions
    await database.society.add_transaction(soc.guild.id, Transaction(type="CR", amount=Decimal("5"), event_id="777"))
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.prepare_event, itx, event_id="777", create_discord_event=True)
    assert deleted == [discord_event.id]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and len(society.event_transactions["777"]) == 1
    assert list(recent_event_ids[soc.guild.id]) == [("Games Night", "777")]

    # and without a discord event, the old one goes
    await invoke(cog.prepare_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.discord_event_id_lookup == {} and soc.guild.scheduled_events == {}


@pytest.mark.parametrize("event_id, payload, error", [
    ("abc", None, "Invalid event id."),
    ("777", 503, "Invalid event id."),
    ("777", {"success": False, "error": "Event not found"}, "Invalid event id."),
    ("777", event_details(777, society_id=1), "You're not the owner of this event!"),
    ("777", event_details(777, start=datetime.now(TZ) - timedelta(hours=1)), "Event has already started."),
    ("777", event_details(777, with_end=False), "Event has no end time."),
    ("777", event_details(777, end=datetime.now(TZ) + timedelta(days=6 * 366)), "more than 5 years"),
])
async def test_prepare_event_errors(soc, rubric_api, event_id, payload, error):
    await set_up_rubric(soc.guild.id)
    if payload is not None:
        rubric_api.responses[EVENT_DETAILS] = payload
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).prepare_event, itx, event_id=event_id, create_discord_event=True)
    assert error in itx.text()
    assert await database.society.get_by_id(soc.guild.id) is None and soc.guild.scheduled_events == {}


# --- the event lifecycle ---

async def prepared_event_with_transactions(soc, rubric_api) -> tuple[Transaction, Transaction]:
    await set_up_rubric(soc.guild.id)
    rubric_api.responses[EVENT_DETAILS] = event_details(777)
    await invoke(Society(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.exec), event_id="777",
                 create_discord_event=True)
    income = Transaction(type="CR", amount=Decimal("120"), description="Tickets", event_id="777")
    expense = Transaction(type="DR", amount=Decimal("45.50"), description="Pizza", event_id="777",
                          receipt_id="receipt-1", person="Ash")
    for t in (income, expense):
        assert await database.society.add_transaction(soc.guild.id, t) is None
    return income, expense


async def test_commit_event_needs_prepare_and_form(soc, rubric_api, drive):
    cog = Society(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.commit_event, itx, event_id="777")
    assert "/society prepare_event <event_id>" in itx.text()

    await prepared_event_with_transactions(soc, rubric_api)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.commit_event, itx, event_id="777")
    assert "No attendance form detected" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []


async def test_event_lifecycle_prepare_commit_cull(soc, rubric_api, drive):
    deleted_events = track_event_deletes(soc.guild)
    income, expense = await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    drive.responses = [{"timestamp": "1", "zID": "z1234567"}, {"timestamp": "2", "zID": "z1234567"},
                       {"timestamp": "3", "zID": "nope"}]
    cog = Society(soc.bot)

    # transactions stay on the event until committed
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []
    assert society.event_transactions["777"] == [income.id, expense.id]
    assert society.receipts_lookup["777"] == ["receipt-1"]

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.commit_event, itx, event_id="777")
    summary, receipt = itx.log
    text = summary.text()
    assert "2 Transactions have been pushed to ledger." in text
    assert "3 responses\n1 unique valid zIDs\n0 verified members\n1 missing/invalid zIDs" in text
    assert "Society owes **Ash** $45.50" in text
    assert [f.filename for f in summary.files] == ["Attendance Spreadsheet.xlsx", "Transactions Spreadsheet.xlsx"]
    assert "Receipt receipt-1.pdf (ID: receipt-1)" in receipt.text() and "Pizza" in receipt.text()
    assert receipt.ephemeral and [f.filename for f in receipt.files] == ["receipt-1.pdf"]

    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == [income.id, expense.id]

    # committing twice doesn't double count
    await invoke(cog.commit_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == [income.id, expense.id]

    # cull keeps the ledger, drops the event and its files
    discord_event_id = society.discord_event_id_lookup["777"]
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.cull_event, itx, event_id="777")
    assert "Event has been culled." in itx.text()
    assert sorted(drive.deleted) == ["form-777", "receipt-1"]
    assert deleted_events == [discord_event_id]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    assert society.ledger_transactions == [income.id, expense.id]
    assert set(society.transactions) == {income.id, expense.id}
    assert all(t.event_id is None and t.receipt_id is None for t in society.transactions.values())
    assert "777" not in society.event_transactions and "777" not in society.form_id_lookup
    assert society.discord_event_id_lookup == {} and society.receipt_transaction_lookup == {}
    assert all(event_id != "777" for _, event_id in recent_event_ids[soc.guild.id])


async def test_commit_event_without_pushing(soc, rubric_api, drive):
    await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).commit_event, itx, event_id="777", push_to_ledger=False)
    assert "2 Transactions have **not** been pushed to ledger." in itx.text()
    assert "0 responses" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []


async def test_cull_uncommitted_event_drops_its_transactions(soc, rubric_api, drive, monkeypatch):
    await prepared_event_with_transactions(soc, rubric_api)

    async def failing_delete(_file_id):
        raise GoogleHttpError("gone")
    # a google error deleting a file mustn't stop the cull
    monkeypatch.setattr("cogs.society.society.delete_file_from_drive", failing_delete)
    soc.guild.scheduled_events.clear()  # discord event deleted by hand, NotFound is fine
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).cull_event, itx, event_id="777")
    assert "Event has been culled." in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.transactions == {} and society.event_transactions == {}


async def test_cull_unprepared_event(soc):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).cull_event, itx, event_id="404")
    assert "/society prepare_event <event_id>" in itx.text()


# --- activity grants ---

GRANT_QUESTIONS = [
    {"questionId": "44601", "questionType": "select_events", "options": [{"optionId": 31746}]},
    {"questionId": "47099", "questionType": "grant_type",
     "options": [{"optionId": 36036, "description": "Social Event"}, {"optionId": 36039, "description": "Other "}]},
    {"questionId": "44645", "questionType": "multichoice",
     "options": [{"optionId": 31817, "description": "$1-200"}, {"optionId": 31816, "description": "No"},
                 {"optionId": 31818, "description": "$200+"}]},
    {"questionId": "44654", "questionType": "number", "options": [{"optionId": 31830}]},
    {"questionId": "44656", "questionType": "table_upload",
     "options": [{"optionId": 31832, "description": "Receipts/Invoices"}, {"optionId": 31833, "description": "File Upload"}]},
]


class FakePhoto:
    filename, content_type = "crowd.jpg", "image/jpeg"

    async def read(self):
        return b"jpeg"


async def committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch):
    await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    drive.responses = [{"timestamp": "1", "zID": "z1234567"}, {"timestamp": "2", "zID": "z7654321"}]
    if await database.verify.get_by_id(soc.guild.id) is None:
        await database.verify.set_settings(soc.guild.id, 1, 2)
    await database.verify.insert_verified_user(
        soc.guild.id, VerifiedUser(user_id=soc.exec.id, name="Exec Person", email="z1111111@ad.unsw.edu.au"))
    uploads = []

    async def fake_upload(data, filename):
        uploads.append(filename)
        return f"https://files/{filename}"
    monkeypatch.setattr("cogs.society.society.upload_file", fake_upload)
    rubric_api.responses["getForm"] = {"questions": GRANT_QUESTIONS}
    rubric_api.responses["submitFormResponse"] = {"uuid": "grant-uuid"}
    return uploads


async def commit_with_grant(soc, **kwargs):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).commit_event, itx, event_id="777",
                 **({"grant_category": "Social Event", "photo": FakePhoto()} | kwargs))
    return itx


async def event_status_text(soc, event_id=None):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).event_status, itx, **({"event_id": event_id} if event_id else {}))
    return itx.text()


async def test_commit_event_applies_for_activity_grant_once(soc, rubric_api, drive, monkeypatch):
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)

    # without the grant options the event still commits, but nothing goes to Arc
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).commit_event, itx, event_id="777")
    assert "Not applied. Re-run this with `grant_category` and `photo`" in itx.text()
    assert rubric_api.called("submitFormResponse") == []
    assert "Committed, no activity grant" in await event_status_text(soc, "777")

    itx = await commit_with_grant(soc, joint_with="Chess Soc")
    assert "Submitted to Arc (`grant-uuid`)" in itx.text()
    [sent] = rubric_api.called("submitFormResponse")
    assert sent["form_id"] == 5418 and sent["onlycheck"] is False
    answers = {q["questionId"]: q.get("responses") for q in sent["questions"]}
    assert answers["44601"][0]["optionId"] == "777" and answers["44601"][0]["value"].startswith("Games Night: ")
    assert answers["47099"] == [{"optionId": "36036", "value": "Social Event"}]
    # income $120 beats expenses $45.50, so the $1-200 bracket with the income filled in
    assert answers["44645"] == [{"optionId": "31817", "value": "$1-200"}]
    assert answers["44654"] == [{"optionId": 31830, "value": "120.00"}]
    assert answers["44656"] == [{"optionId": "31832", "value": "Pizza", "rowId": 0},
                                {"optionId": "31833", "value": "https://files/receipt-1.pdf", "rowId": 0}]
    assert sorted(uploads) == ["Attendance.xlsx", "Income and expenditure.xlsx", "crowd.jpg", "receipt-1.pdf"]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" in society.committed_events
    grant = society.activity_grants["777"]
    assert (grant.uuid, grant.status, grant.submitted_by) == ("grant-uuid", "submitted", soc.exec.id)

    # only ever once per event
    itx = await commit_with_grant(soc)
    assert "Already applied" in itx.text() and len(rubric_api.called("submitFormResponse")) == 1

    # status follows rubric, and cull is blocked while a grant exists
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "submitted"}]}
    assert "Waiting on activity grant" in await event_status_text(soc)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).cull_event, itx, event_id="777")
    assert "withdraw_grant 777" in itx.text()

    # once Arc approves it, it can't be reversed
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "approved"}]}
    assert "Activity grant approved" in await event_status_text(soc, "777")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).withdraw_grant, itx, event_id="777")
    assert "can't be reversed" in itx.text() and rubric_api.called("archiveSubmission") == []
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants["777"].status == "approved"


async def test_withdraw_pending_grant_then_resubmit(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    await commit_with_grant(soc)
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "submitted"}]}
    rubric_api.responses["archiveSubmission"] = {}

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).withdraw_grant, itx, event_id="777")
    assert "Activity grant withdrawn" in itx.text()
    assert [d["uuid"] for d in rubric_api.called("archiveSubmission")] == ["grant-uuid"]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants == {}

    itx = await commit_with_grant(soc)
    assert "Submitted to Arc" in itx.text() and len(rubric_api.called("submitFormResponse")) == 2


async def test_failed_grant_submission_frees_the_event(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    rubric_api.responses["submitFormResponse"] = 503
    itx = await commit_with_grant(soc)
    assert "Not submitted" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants == {} and "777" in society.committed_events

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Society(soc.bot).withdraw_grant, itx, event_id="777")
    assert "no activity grant" in itx.text()


def test_event_stage():
    start = datetime(2026, 11, 8, 18, tzinfo=TZ)
    end = start + timedelta(hours=3)
    assert event_stage(start, end, start - timedelta(days=1), False, None) == "📅 Upcoming"
    assert event_stage(start, end, start + timedelta(hours=1), False, None) == "🟢 Running"
    assert event_stage(start, end, end + timedelta(hours=1), False, None) == "🏁 Ended, waiting to be committed"
    assert event_stage(start, end, end, True, None) == "📒 Committed, no activity grant"
    assert event_stage(None, None, end, False, None).startswith("📋 Prepared")
    assert event_stage(start, end, end, True, GrantSubmission(status="rejected")) == "❌ Activity grant rejected"
