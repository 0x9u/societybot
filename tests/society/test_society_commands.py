"""End to end tests for /society commands: event listing and the event accounting lifecycle
(prepare_event -> transactions on the event -> commit_event to the ledger -> cull_event) on a real database."""
import io
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from cogs.society.event import event_stage
from cogs.society.grant import Grant
from database import database, Transaction, ExecDetails
from database.society import GrantSubmission
from cogs.society.event import Event, EventFileForm
from tests.society.harness import FakeInteraction, invoke
from tests.society.test_rubric_commands import FakeRubric, set_up_rubric
from utils.permissions import PermissionError
from utils.society.google import GoogleHttpError
from utils.society.rubric import TICKET_LIST_ENDPOINT
from utils.society.society import recent_events

EVENT_DETAILS = "https://appserver.getqpay.com:9090/AppServerSwapnil/event/details"
TZ = ZoneInfo("Australia/Sydney")


@pytest.fixture
def rubric_api(monkeypatch) -> FakeRubric:
    fake = FakeRubric()
    fake.responses[TICKET_LIST_ENDPOINT] = {"allTickets": []}  # committing syncs tickets first
    monkeypatch.setattr("utils.society.rubric.aiohttp", fake)
    return fake


@pytest.fixture
def drive(monkeypatch):
    """Google drive/forms fakes. `drive.deleted` collects deleted file ids, `drive.responses` the form answers."""
    class Drive:
        deleted: list[str] = []
        uploaded: list[str] = []
        responses: list[dict[str, str]] = []

    async def delete(file_id):
        Drive.deleted.append(file_id)

    async def upload(_buffer, name, _mimetype, _folder="default"):
        Drive.uploaded.append(name)
        return f"drive-{len(Drive.uploaded)}"

    async def download(file_id):
        return io.BytesIO(b"%PDF receipt"), f"{file_id}.pdf"

    async def form_responses(_form_id):
        return [dict(r) for r in Drive.responses]

    Drive.deleted, Drive.uploaded, Drive.responses = [], [], []
    monkeypatch.setattr("cogs.society.event.upload_file_to_drive", upload)
    monkeypatch.setattr("cogs.society.event.delete_file_from_drive", delete)
    monkeypatch.setattr("cogs.society.event.download_file_from_drive", download)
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
    Event(soc.bot)
    with pytest.raises(PermissionError):
        await invoke(Event(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.member), event_id="1")
    with pytest.raises(PermissionError):
        await invoke(Event(soc.bot).commit_event, FakeInteraction(soc.bot, soc.member), event_id="1")
    assert await database.society.get_by_id(soc.guild.id) is None


async def test_commands_need_rubric_set_up(soc, rubric_api):
    Event(soc.bot)
    for command, kwargs in [(Event(soc.bot).list_events, {}), (Event(soc.bot).prepare_event, dict(event_id="1"))]:
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(command, itx, **kwargs)
        assert "rubric isn't set up" in itx.text()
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
    occurrence = {"eventname": "Weekly Lunch", "eventaddress": "Quad", "totalpaid": 0, "totalScanned": 0, "totalrev": 0}
    rubric_api.responses["getRecurringEventsBySeriesId"] = {"events": [
        {**occurrence, "eventid": 302, "eventtime": "2026-12-10 12:00:00", "eventendtime": "2026-12-10 13:00:00"},
        {**occurrence, "eventid": 301, "eventtime": "2026-12-03 12:00:00", "eventendtime": "2026-12-03 13:00:00"}]}
    await database.society.prepare_event(soc.guild.id, "200", None)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx)
    text = itx.text()
    assert "Games Night\n`100` · " in text and "Not set up" in text
    assert "[Rubric event](https://rubric/e/100)" in text
    assert "Trivia\n`200` · " in text and "Prepared" in text
    assert "Weekly Lunch (ID: 300) · 2 dates\n`301` · " in text and "`302` · " in text
    assert text.index("`301`") < text.index("`302`")  # soonest first
    assert rubric_api.called("getRecurringEventsBySeriesId")[0]["series_id"] == 300


async def test_list_events_survives_a_series_failing(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses["getSocietyPortalTicketingHomePage"] = {"eventdetails": {
        "recurringEvents": [{"eventid": 300, "eventTime": "2026-12-03 12:00:00", "eventname": "Weekly Lunch"}]}}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx)
    assert "Weekly Lunch (ID: 300)" in itx.text() and "couldn't load its dates" in itx.text()


async def test_list_events_rubric_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx)
    assert "503" in itx.text()


async def test_list_recurring_events(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses["getRecurringEventsBySeriesId"] = {"events": [
        {"eventid": 301, "eventname": "Weekly Lunch", "eventaddress": "Quad", "totalpaid": 0, "totalScanned": 0,
         "totalrev": 0, "eventtime": "2026-12-03 12:00:00", "eventendtime": "2026-12-03 13:00:00"}]}
    Event(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx, recurring_event_id="300")
    assert "Dates of recurring event 300" in itx.text()
    assert "Weekly Lunch\n`301` · " in itx.text()
    assert rubric_api.called("getRecurringEventsBySeriesId")[0]["series_id"] == 300

    # asked again soon after, saved dates are used even w/ rubric down
    rubric_api.responses["getRecurringEventsBySeriesId"] = 500
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx, recurring_event_id="300")
    assert "Weekly Lunch\n`301` · " in itx.text()
    assert len(rubric_api.called("getRecurringEventsBySeriesId")) == 1

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx, recurring_event_id="abc")
    assert "not a valid recurring event ID" in itx.text()

    # series that isnt saved still reports the outage
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).list_events, itx, recurring_event_id="400")
    assert "500" in itx.text()


# --- prepare_event ---

async def test_prepare_event_with_discord_event(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    deleted = track_event_deletes(soc.guild)
    rubric_api.responses[EVENT_DETAILS] = event_details(777)
    Event(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, itx, event_id="777", create_discord_event=True)
    assert "event prepared" in itx.text()
    [discord_event] = soc.guild.scheduled_events.values()
    assert (discord_event.name, discord_event.description, discord_event.location) == (
        "Games Night", "Board games", "Library")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    assert society.event_transactions == {"777": []} and society.receipts_lookup == {"777": []}
    assert society.discord_event_id_lookup == {"777": discord_event.id}
    assert (await recent_events(soc.guild.id))[0] == ("Games Night", "777")
    assert rubric_api.called(EVENT_DETAILS)[0]["eventId"] == "777"

    # preparing again replaces the discord event and keeps the event's transactions
    await database.society.add_transaction(soc.guild.id, Transaction(type="CR", amount=Decimal("5"), event_id="777"))
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, itx, event_id="777", create_discord_event=True)
    assert deleted == [discord_event.id]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and len(society.event_transactions["777"]) == 1
    assert await recent_events(soc.guild.id) == [("Games Night", "777")]

    # preparing again without create_discord_event (e.g. to mark the AGM) keeps it
    [kept] = soc.guild.scheduled_events
    await invoke(Event(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.exec), event_id="777", agm=True)
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.discord_event_id_lookup == {"777": kept} and deleted == [discord_event.id]


@pytest.mark.parametrize("event_id, payload, error", [
    ("abc", None, "that's not a valid event id"),
    ("777", 503, "that's not a valid event id"),
    ("777", {"success": False, "error": "Event not found"}, "that's not a valid event id"),
    ("777", event_details(777, society_id=1), "not your event"),
    ("777", event_details(777, start=datetime.now(TZ) - timedelta(hours=1)), "event already started"),
    ("777", event_details(777, with_end=False), "event has no end time"),
    ("777", event_details(777, end=datetime.now(TZ) + timedelta(days=6 * 366)), "longer than 5 years"),
])
async def test_prepare_event_errors(soc, rubric_api, event_id, payload, error):
    await set_up_rubric(soc.guild.id)
    if payload is not None:
        rubric_api.responses[EVENT_DETAILS] = payload
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, itx, event_id=event_id, create_discord_event=True)
    assert error in itx.text()
    assert await database.society.get_by_id(soc.guild.id) is None and soc.guild.scheduled_events == {}


@pytest.mark.parametrize("start", [timedelta(hours=-1), timedelta(days=-30)])
async def test_prepare_works_after_the_event_started_without_a_discord_event(soc, rubric_api, start):
    await set_up_rubric(soc.guild.id)
    begins = datetime.now(TZ) + start
    rubric_api.responses[EVENT_DETAILS] = event_details(777, start=begins, end=begins + timedelta(hours=3))
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, itx, event_id="777")
    assert "event prepared" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.event_transactions == {"777": []}


# --- the event lifecycle ---

async def prepared_event_with_transactions(soc, rubric_api) -> tuple[Transaction, Transaction]:
    await set_up_rubric(soc.guild.id)
    rubric_api.responses[EVENT_DETAILS] = event_details(777)
    await invoke(Event(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.exec), event_id="777",
                 create_discord_event=True)
    income = Transaction(type="CR", amount=Decimal("120"), description="Tickets", event_id="777")
    expense = Transaction(type="DR", amount=Decimal("45.50"), description="Pizza", event_id="777",
                          receipt_id="receipt-1", person="Ash")
    for t in (income, expense):
        assert await database.society.add_transaction(soc.guild.id, t) is None
    return income, expense


async def test_commit_event_needs_prepare_and_form(soc, rubric_api, drive):
    Event(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "/event prepare" in itx.text()

    await prepared_event_with_transactions(soc, rubric_api)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "no attendance form yet" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []


async def test_event_lifecycle_prepare_commit_cull(soc, rubric_api, drive):
    deleted_events = track_event_deletes(soc.guild)
    income, expense = await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    drive.responses = [{"timestamp": "1", "zID": "z1234567"}, {"timestamp": "2", "zID": "z1234567"},
                       {"timestamp": "3", "zID": "nope"}]
    Event(soc.bot)

    # transactions stay on the event until committed
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []
    assert society.event_transactions["777"] == [income.id, expense.id]
    assert society.receipts_lookup["777"] == ["receipt-1"]

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    summary, receipt = itx.log
    text = summary.text()
    assert "2 transactions pushed to the ledger" in text
    assert "2 responses\n1 unique valid zIDs\n0 verified members\n1 missing/invalid zIDs" in text
    assert "society owes **Ash** $45.50" in text
    assert [f.filename for f in summary.files] == ["Attendance Spreadsheet.xlsx", "Transactions Spreadsheet.xlsx"]
    assert "Receipt receipt-1.pdf (ID: receipt-1)" in receipt.text() and "Pizza" in receipt.text()
    assert receipt.ephemeral and [f.filename for f in receipt.files] == ["receipt-1.pdf"]

    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == [income.id, expense.id]

    # committing twice doesnt double count
    await invoke(Event(soc.bot).commit_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == [income.id, expense.id]

    # cull keeps the ledger, drops the event and its files
    discord_event_id = society.discord_event_id_lookup["777"]
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).cull_event, itx, event_id="777")
    assert "event culled" in itx.text()
    assert sorted(drive.deleted) == ["form-777", "receipt-1"]
    assert deleted_events == [discord_event_id]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None
    assert society.ledger_transactions == [income.id, expense.id]
    assert set(society.transactions) == {income.id, expense.id}
    assert all(t.event_id is None and t.receipt_id is None for t in society.transactions.values())
    assert "777" not in society.event_transactions and "777" not in society.form_id_lookup
    assert society.discord_event_id_lookup == {} and society.receipt_transaction_lookup == {}
    assert all(event_id != "777" for _, event_id in await recent_events(soc.guild.id))


async def test_commit_records_ticket_sales_first(soc, rubric_api, drive):
    await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    rubric_api.responses[TICKET_LIST_ENDPOINT] = {"allTickets": [
        {"ticketid": "1", "tickettypename": "GA", "totalbill": "$10.00", "paid": True}]}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "3 transactions pushed to the ledger" in itx.text()


async def test_commit_stops_if_tickets_cant_be_fetched(soc, rubric_api, drive):
    await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    rubric_api.responses[TICKET_LIST_ENDPOINT] = 503
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "nothing committed" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777", sync_tickets=False)
    assert "2 transactions pushed to the ledger" in itx.text()


async def test_commit_event_without_pushing(soc, rubric_api, drive):
    await prepared_event_with_transactions(soc, rubric_api)
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777", push_to_ledger=False, grant_category="Social Event")
    assert "only gets submitted when pushing to the ledger" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777", push_to_ledger=False)
    assert "2 transactions **not** pushed to the ledger" in itx.text()
    assert "0 responses" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []


async def test_cull_uncommitted_event_drops_its_transactions(soc, rubric_api, drive, monkeypatch):
    await prepared_event_with_transactions(soc, rubric_api)

    async def failing_delete(_file_id):
        raise GoogleHttpError("gone")
    # google error deleting a file mustnt stop the cull
    monkeypatch.setattr("cogs.society.event.delete_file_from_drive", failing_delete)
    soc.guild.scheduled_events.clear()  # discord event deleted by hand, NotFound is fine
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).cull_event, itx, event_id="777")
    assert "event culled" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.transactions == {} and society.event_transactions == {}


async def upload(soc, kind: str, attachment=None, user=None):
    """what the /event status upload buttons open"""
    itx = FakeInteraction(soc.bot, user or soc.exec)
    form = EventFileForm("777", kind)
    form.file._values = [attachment or FakePhoto()]  # type: ignore[list-item]  # what discord fills in
    await form.on_submit(itx)  # type: ignore[arg-type]
    return itx


async def test_event_photos_upload_to_drive_and_are_deleted_on_cull(soc, rubric_api, drive, monkeypatch):
    uploaded = []

    async def upload_file(buffer, name, mimetype, folder):
        uploaded.append((name, mimetype, folder))
        return f"photo-{len(uploaded)}"
    monkeypatch.setattr("cogs.society.event.upload_file_to_drive", upload_file)
    Event(soc.bot)

    assert "prepare 777" in (await upload(soc, "photo")).text() and uploaded == []

    await prepared_event_with_transactions(soc, rubric_api)
    not_image = FakePhoto()
    not_image.filename, not_image.content_type = "crowd.gif", "image/gif"
    assert "PDF, PNG, JPG or JPEG" in (await upload(soc, "photo", not_image)).text() and uploaded == []

    assert "activity photo saved" in (await upload(soc, "photo")).text()
    await upload(soc, "photo")
    assert uploaded == [("crowd.jpg", "image/jpeg", "event_photos")] * 2
    society = await database.society.get_by_id(soc.guild.id)
    # new photo replaces the old one, which gets deleted from drive
    assert society is not None and society.event_photos == {"777": ["photo-2"]} and drive.deleted == ["photo-1"]

    soc.guild.scheduled_events.clear()  # fake discord event cant be deleted
    await invoke(Event(soc.bot).cull_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    assert "photo-2" in drive.deleted
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.event_photos == {}


async def test_event_marketing_and_risk_uploads_replace_and_are_deleted_on_cull(soc, rubric_api, drive):
    Event(soc.bot)
    assert "prepare 777" in (await upload(soc, "marketing")).text() and drive.uploaded == []

    await prepared_event_with_transactions(soc, rubric_api)
    assert "marketing image saved" in (await upload(soc, "marketing")).text()
    assert "marketing image replaced" in (await upload(soc, "marketing")).text() and drive.deleted == ["drive-1"]
    assert "risk assessment saved" in (await upload(soc, "risk")).text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.event_marketing == {"777": "drive-2"} and society.event_risk == {"777": "drive-3"}

    soc.guild.scheduled_events.clear()  # fake discord event cant be deleted
    await invoke(Event(soc.bot).cull_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    assert {"drive-2", "drive-3"} <= set(drive.deleted)
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.event_marketing == {} and society.event_risk == {}


async def test_status_offers_the_risk_assessment_only_when_needed(soc, rubric_api, drive):
    await prepared_event_with_transactions(soc, rubric_api)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).status, itx, event_id="777")
    assert [b.label for b in itx.last.view.children] == ["Upload activity photo", "Upload marketing image"]
    assert "Risk assessment" not in itx.text()

    await database.society.set_risk_needed(soc.guild.id, "777", True)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).status, itx, event_id="777")
    assert "Upload risk assessment" in [b.label for b in itx.last.view.children] and "Risk assessment" in itx.text()

    stranger = FakeInteraction(soc.bot, soc.member)
    await itx.last.view.children[0].callback(stranger)
    assert "/event status" in stranger.text()


async def test_cull_unprepared_event(soc):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).cull_event, itx, event_id="404")
    assert "/event prepare" in itx.text()


async def test_cancelled_cull_deletes_nothing(soc, drive):
    await database.society.prepare_event(soc.guild.id, "778", None)
    itx = FakeInteraction(soc.bot, soc.exec, press=["cancel"])
    await invoke(Event(soc.bot).cull_event, itx, event_id="778")
    assert "activity or asset grants" in itx.text() and "cull cancelled" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "778" in society.event_transactions and drive.deleted == []


# --- activity grants ---

GRANT_QUESTIONS = [
    {"questionId": "44598", "questionType": "text", "options": [{"optionId": 31700}]},
    {"questionId": "44599", "questionType": "text", "options": [{"optionId": 31701}]},
    {"questionId": "44601", "questionType": "select_events", "options": [{"optionId": 31746}]},
    {"questionId": "47099", "questionType": "grant_type",
     "options": [{"optionId": 36036, "description": "Social Event"}, {"optionId": 36039, "description": "Other "}]},
    {"questionId": "44645", "questionType": "multichoice",
     "options": [{"optionId": 31817, "description": "$1-200"}, {"optionId": 31816, "description": "No"},
                 {"optionId": 31818, "description": "$200+"}]},
    {"questionId": "44654", "questionType": "number", "options": [{"optionId": 31830}]},
    {"questionId": "44657", "questionType": "text", "options": [{"optionId": 31840}]},
    {"questionId": "44656", "questionType": "table_upload",
     "options": [{"optionId": 31832, "description": "Receipts/Invoices"}, {"optionId": 31833, "description": "File Upload"}]},
]


class FakePhoto:
    filename, content_type = "crowd.jpg", "image/jpeg"

    async def read(self):
        return b"jpeg"


async def committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch, photo=True):
    await prepared_event_with_transactions(soc, rubric_api)
    if photo:
        assert await database.society.add_event_photo(soc.guild.id, "777", "crowd")
    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    drive.responses = [{"timestamp": "1", "zID": "z1234567"}, {"timestamp": "2", "zID": "z7654321"}]
    await database.exec_details.insert(ExecDetails(_id=soc.exec.id, full_name="Exec Person", zid="z1111111",
                                                   phone="0400000000"))
    uploads = []

    async def fake_upload(data, filename):
        uploads.append(filename)
        return f"https://files/{filename}"
    monkeypatch.setattr("cogs.society.event.upload_file", fake_upload)
    rubric_api.responses["getForm"] = {"questions": GRANT_QUESTIONS}
    rubric_api.responses["submitFormResponse"] = {"uuid": "grant-uuid"}
    rubric_api.responses["getFormSubmission"] = {"formid": 5418}
    return uploads


async def commit_with_grant(soc, **kwargs):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777",
                 **({"grant_category": "Social Event"} | kwargs))
    return itx


async def event_status_text(soc, event_id="777"):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).status, itx, event_id=event_id)
    return itx.text()


async def test_commit_event_applies_for_activity_grant_once(soc, rubric_api, drive, monkeypatch):
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)

    # without the grant options the event still commits, but nothing goes to arc
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "not applied, re-run this with `grant_category`" in itx.text()
    assert rubric_api.called("submitFormResponse") == []
    assert "Committed, no activity grant" in await event_status_text(soc, "777")

    itx = await commit_with_grant(soc, joint_with="Chess Soc")
    assert "submitted to Arc (`grant-uuid`)" in itx.text()
    [sent] = rubric_api.called("submitFormResponse")
    # any onlycheck, even false, makes rubric validate without saving
    assert sent["form_id"] == 5418 and "onlycheck" not in sent and sent["societyid"] == sent["societyID"]
    assert rubric_api.called("getFormSubmission")[-1]["uuid"] == "grant-uuid"
    assert "fid=5418" in rubric_api.called("getForm")[0]["currentUrl"]  # rubric errors without it
    answers = {q["questionId"]: q.get("responses") for q in sent["questions"]}
    # contact is the exec's saved details, not their /verify record
    assert answers["44598"] == [{"optionId": 31700, "value": "Exec Person"}]
    assert answers["44599"] == [{"optionId": 31701, "value": "z1111111@ad.unsw.edu.au"}]
    assert answers["44601"][0]["optionId"] == "777" and answers["44601"][0]["value"].startswith("Games Night: ")
    assert answers["47099"] == [{"optionId": "36036", "value": "Social Event"}]
    # income $120 beats expenses $45.50, so the $1-200 bracket w/ income filled in
    assert answers["44645"] == [{"optionId": "31817", "value": "$1-200"}]
    assert answers["44654"] == [{"optionId": 31830, "value": "120.00"}]
    assert answers["44656"] == [{"optionId": "31832", "value": "Pizza", "rowId": 0},
                                {"optionId": "31833", "value": "https://files/receipt-1.pdf", "rowId": 0}]
    assert sorted(uploads) == ["Attendance.xlsx", "Income and expenditure.xlsx", "crowd.pdf", "receipt-1.pdf"]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" in society.committed_events
    grant = society.activity_grants["777"]
    assert (grant.uuid, grant.status, grant.submitted_by) == ("grant-uuid", "submitted", soc.exec.id)

    # only ever once per event
    itx = await commit_with_grant(soc)
    assert "already applied" in itx.text() and len(rubric_api.called("submitFormResponse")) == 1

    # status follows rubric, and cull is blocked while a grant exists
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "submitted"}]}
    assert "Waiting on activity grant" in await event_status_text(soc)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).cull_event, itx, event_id="777")
    assert "withdraw_activity 777" in itx.text()

    # once arc approves it, it cant be reversed
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "approved"}]}
    assert "Activity grant approved" in await event_status_text(soc, "777")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).withdraw_activity_grant, itx, event_id="777")
    assert "can't undo it" in itx.text() and rubric_api.called("archiveSubmission") == []
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants["777"].status == "approved"


async def test_activity_grant_needs_an_uploaded_photo(soc, rubric_api, drive, monkeypatch):
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch, photo=False)
    no_photo = await commit_with_grant(soc)
    assert "/event status" in no_photo.text() and rubric_api.called("submitFormResponse") == []

    assert await database.society.add_event_photo(soc.guild.id, "777", "stored-photo")
    itx = await commit_with_grant(soc)
    assert "submitted to Arc" in itx.text()
    assert "stored-photo.pdf" in uploads and drive.uploaded == [] and drive.deleted == []


async def test_activity_grant_skips_stored_files_arc_rejects(soc, rubric_api, drive, monkeypatch):
    # photos uploaded before the type check can be gifs, arc rejects those and an upper case .PNG
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch, photo=False)
    names = {"old-gif": "funny.gif", "crowd": "Crowd.PNG", "newer-gif": "later.gif", "poster": "poster.webp"}

    async def download(file_id):
        return io.BytesIO(b"data"), names.get(file_id, f"{file_id}.pdf")
    monkeypatch.setattr("cogs.society.event.download_file_from_drive", download)
    for photo in ["old-gif", "crowd", "newer-gif"]:  # stored before photos replaced each other
        assert await database.society.add_event_photo(soc.guild.id, "777", photo)
    assert (await database.society.set_event_marketing(soc.guild.id, "777", "poster"))[0]
    itx = await commit_with_grant(soc)
    assert "submitted to Arc" in itx.text()
    assert "Crowd.png" in uploads and "poster.webp" not in uploads and not any(u.endswith(".gif") for u in uploads)


async def test_activity_grant_names_receipts_arc_rejects(soc, rubric_api, drive, monkeypatch):
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    names = {"receipt-1": "IMG_1.HEIC"}

    async def download(file_id):
        return io.BytesIO(b"data"), names.get(file_id, f"{file_id}.pdf")
    monkeypatch.setattr("cogs.society.event.download_file_from_drive", download)
    itx = await commit_with_grant(soc)
    assert "receipt IMG_1.HEIC has to be a PDF" in itx.text() and rubric_api.called("submitFormResponse") == []
    assert (await database.society.get_by_id(soc.guild.id)).activity_grants == {}  # type: ignore[union-attr]

    names["receipt-1"] = "Receipt.PDF"
    assert "submitted to Arc" in (await commit_with_grant(soc)).text()
    assert "Receipt.pdf" in uploads


async def test_activity_grant_with_only_rejected_photos_isnt_applied(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch, photo=False)

    async def download(file_id):
        return io.BytesIO(b"GIF89a"), "funny.gif"
    monkeypatch.setattr("cogs.society.event.download_file_from_drive", download)
    assert await database.society.add_event_photo(soc.guild.id, "777", "old-gif")
    itx = await commit_with_grant(soc)
    assert "none of the uploaded photos" in itx.text() and rubric_api.called("submitFormResponse") == []
    assert (await database.society.get_by_id(soc.guild.id)).activity_grants == {}  # type: ignore[union-attr]  # can retry


async def test_grant_rubric_did_not_save_is_not_recorded(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    rubric_api.responses["getFormSubmission"] = {"success": False, "usererror": "Sorry, this is not a valid form."}
    itx = await commit_with_grant(soc)
    assert "didn't save it" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" not in society.activity_grants  # free to rerun


async def test_activity_grant_uses_uploaded_marketing_image(soc, rubric_api, drive, monkeypatch):
    uploads = await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    assert (await database.society.set_event_marketing(soc.guild.id, "777", "poster"))[0]
    itx = await commit_with_grant(soc)
    assert "submitted to Arc" in itx.text()
    answers = {q["questionId"]: q.get("responses") for q in rubric_api.called("submitFormResponse")[-1]["questions"]}
    assert answers["44657"] == [{"optionId": 31840, "value": "https://files/poster.pdf"}]  # downloaded from drive
    assert "poster.pdf" in uploads and "poster" not in drive.deleted


async def test_activity_grant_needs_saved_exec_details(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    await database.exec_details.delete_by_id(soc.exec.id)
    itx = await commit_with_grant(soc)
    assert "/exec set_details" in itx.text()
    assert rubric_api.called("submitFormResponse") == []


async def test_withdraw_pending_grant_then_resubmit(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    await commit_with_grant(soc)
    rubric_api.responses["getSocietyForms"] = {"submissions": [{"uuid": "grant-uuid", "status": "submitted"}]}
    rubric_api.responses["archiveSubmission"] = {}

    # rubric says success to this and changes nothing, so it cant be sent or the grant freed
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).withdraw_activity_grant, itx, event_id="777")
    assert "ask arc to reject it" in itx.text() and rubric_api.called("archiveSubmission") == []
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "777" in society.activity_grants

    rubric_api.responses["getSocietyForms"]["submissions"][0]["allowRescindSubmission"] = True
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).withdraw_activity_grant, itx, event_id="777")
    assert "activity grant withdrawn" in itx.text()
    assert [d["uuid"] for d in rubric_api.called("archiveSubmission")] == ["grant-uuid"]
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants == {}

    itx = await commit_with_grant(soc)
    assert "submitted to Arc" in itx.text() and len(rubric_api.called("submitFormResponse")) == 2


async def test_failed_grant_submission_frees_the_event(soc, rubric_api, drive, monkeypatch):
    await committed_event_ready_for_grant(soc, rubric_api, drive, monkeypatch)
    rubric_api.responses["submitFormResponse"] = 503
    itx = await commit_with_grant(soc)
    assert "not submitted" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.activity_grants == {} and "777" in society.committed_events

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).withdraw_activity_grant, itx, event_id="777")
    assert "no activity grant" in itx.text()


def test_event_stage():
    start = datetime(2026, 11, 8, 18, tzinfo=TZ)
    end = start + timedelta(hours=3)
    assert event_stage(start, end, start - timedelta(days=1), False, None) == "Upcoming"
    assert event_stage(start, end, start + timedelta(hours=1), False, None) == "Running"
    assert event_stage(start, end, end + timedelta(hours=1), False, None) == "Ended, waiting to be committed"
    assert event_stage(start, end, end, True, None) == "Committed, no activity grant"
    assert event_stage(None, None, end, False, None).startswith("Prepared")
    assert event_stage(start, end, end, True, GrantSubmission(status="rejected")) == "Activity grant rejected"


async def test_status_lists_needs_and_outstanding_requests_block_commit(soc, rubric_api, drive):
    from datetime import date
    from database import Claim
    await prepared_event_with_transactions(soc, rubric_api)
    text = await event_status_text(soc, "777")
    assert "Attendance form" in text and "Activity photo" in text and "No outstanding requests" in text

    await database.society.set_form_id_for_event(soc.guild.id, "777", "form-777")
    drive.responses = [{"timestamp": "1", "zID": "z1234567"}]
    claim = Claim(guild_id=soc.guild.id, submitter_id=soc.member.id, amount=Decimal("5"), supplier="Coles", description="x",
                  expense_date=date(2026, 1, 1), category="Other", receipt_id="r", event_id="777", status="PENDING_APPROVAL")
    await database.claims.insert(claim)
    text = await event_status_text(soc, "777")
    assert "Attendance form" in text and "No outstanding requests" in text and f"Claim `{claim.id}`" in text

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).commit_event, itx, event_id="777")
    assert "finish these before committing" in itx.text() and claim.id in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.ledger_transactions == []

    await database.claims.set_fields(soc.guild.id, claim.id, {"status": "REJECTED"})
    await invoke(Event(soc.bot).commit_event, FakeInteraction(soc.bot, soc.exec), event_id="777")
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and len(society.ledger_transactions) == 2


def test_grant_files_must_be_pdf_png_or_jpeg():
    from types import SimpleNamespace
    from cogs.society.event import grant_file_type
    def file(name, content_type):
        return SimpleNamespace(filename=name, content_type=content_type)
    assert grant_file_type(file("poster.PDF", "application/pdf")) == "application/pdf"
    assert grant_file_type(file("crowd.jpeg", "image/jpeg")) == grant_file_type(file("crowd.jpg", "image/jpeg")) == "image/jpeg"
    assert grant_file_type(file("crowd.png", None)) == "image/png"  # discord didnt say, extension decides
    for name, content_type in (("crowd.gif", "image/gif"), ("crowd.webp", "image/webp"), ("notes.txt", "text/plain"),
                               ("crowd.png", "application/pdf"), ("crowd.jpg", "application/octet-stream"), ("crowd", "image/png")):
        assert grant_file_type(file(name, content_type)) is None, name


async def test_stale_edits_keep_settles_and_dont_revive_deleted(soc):
    await database.society.prepare_event(soc.guild.id, "500", None)
    t = Transaction(type="CR", amount=Decimal("5"), event_id="500")
    assert await database.society.add_transaction(soc.guild.id, t) is None
    stale = t.model_copy(update={"description": "edited"})  # as read before the edit form opened
    await database.society.settle_transactions(soc.guild.id, [t.id])
    assert await database.society.update_transactions(soc.guild.id, [stale])
    saved = (await database.society.get_by_id(soc.guild.id)).transactions[t.id]  # type: ignore[union-attr]
    assert (saved.description, saved.settled) == ("edited", True)

    await database.society.delete_transaction(soc.guild.id, t.id)
    assert not await database.society.update_transactions(soc.guild.id, [stale])
    assert t.id not in (await database.society.get_by_id(soc.guild.id)).transactions  # type: ignore[union-attr]


async def test_transaction_for_a_culled_event_is_refused(soc, monkeypatch):
    await database.society.prepare_event(soc.guild.id, "501", None)
    real = database.society.get_settings
    culled = False

    async def read_then_cull(oid):
        nonlocal culled
        society = await real(oid)
        if not culled:  # event culled after add_transaction's check read it
            culled = True
            await database.society.cull_event(oid, "501")
        return society
    monkeypatch.setattr(database.society, "get_settings", read_then_cull)
    error = await database.society.add_transaction(soc.guild.id, Transaction(type="CR", amount=Decimal("1"), event_id="501"))
    monkeypatch.undo()
    assert error is not None and "prepare" in error
    assert "501" not in (await database.society.get_by_id(soc.guild.id)).event_transactions  # type: ignore[union-attr]
