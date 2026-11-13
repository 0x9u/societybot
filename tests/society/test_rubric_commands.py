"""End to end tests for /rubric commands. Rubric's HTTP API is faked at the aiohttp layer so the real
request building and response parsing in utils/society/rubric.py run too (payloads per docs/rubric_api.md)."""
import base64
from decimal import Decimal
import io
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import discord
import pandas as pd
import pytest

from cogs.society.rubric import Rubric
from cogs.society.grant import Grant
from utils.society.portal import arc_event_answers
from tests.society.harness import invoke_modal, transactions_cog
from database import database, RubricConfig
from database.portal import ContentRequest
from cogs.society.event import Event
from tests.society.harness import FakeInteraction, FakeTextChannel, invoke
from utils.permissions import PermissionError
from utils.society.society import recent_events

MEMBERSHIP_COUNT = "https://appserver.getqpay.com:9090/AppServerFive/getMembershipsOverview"
SUBMIT_EVENT = "https://appserver.getqpay.com:9090/AppServerSwapnil/submitEvent"


MEMBERSHIP = {"title", "content", "color"}
EVENT_MODAL = {"Event name": "n", "Description": "d", "Anticipated expenditure ($)": "$12.50"}
START, END = "Start (YYYY-MM-DD HH:MM)", "End (YYYY-MM-DD HH:MM)"


def arc_event_form(rubric_api):
    def question(qid, kind, *labels):
        return {"questionId": qid, "questionType": kind, "options": [{"optionId": i, "description": d} for i, d in enumerate(labels)]}
    rubric_api.responses["getForm"] = {"questions": [
        question("43643", "multichoice", "Arc Clubs", "Arc Sport"), question("44141", "multichoice", "In Person Only", "Online Only"),
        question("44142", "multichoice", "Yes", "No"), question("43556", "multicheck", "On-Campus"),
        question("43645", "number", ""), question("43646", "number", "")]}
    rubric_api.responses["submitFormResponse"] = {"uuid": "form-uuid"}
    rubric_api.responses["getFormSubmission"] = {}


class _Resp:
    def __init__(self, status: int, body: dict | None):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def json(self):
        return self.body


class FakeRubric:
    """Stands in for aiohttp in utils.society.rubric. `responses[endpoint]` is a json body (success added)
    or an http status; endpoints without a response answer 503, i.e. Rubric is down."""
    def __init__(self):
        self.responses: dict[str, dict | int] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def ClientSession(self, **_):  # noqa: N802 - mirrors aiohttp.ClientSession
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    def post(self, url, data, headers):
        endpoint, details = data["endpoint"], json.loads(data["details"])
        self.calls.append((endpoint, details))
        body = self.responses.get(endpoint, 503)
        if isinstance(body, int):
            return _Resp(body, None)
        return _Resp(200, {"success": True, **body})

    def called(self, endpoint: str) -> list[dict[str, Any]]:
        return [d for e, d in self.calls if e == endpoint]


@pytest.fixture
def rubric_api(monkeypatch) -> FakeRubric:
    fake = FakeRubric()
    monkeypatch.setattr("utils.society.rubric.aiohttp", fake)
    return fake


async def set_up_rubric(guild_id: int, **fields) -> RubricConfig:
    config = RubricConfig(_id=guild_id, session_id="sess-123", society_id="42", **fields)
    await database.rubrics.update_by_id(guild_id, config, upsert=True)
    return config


def excel(file: discord.File) -> pd.DataFrame:
    fp: io.BytesIO = file.fp  # type: ignore[assignment]
    fp.seek(0)
    return pd.read_excel(fp)


def membership(name: str, email: str) -> dict[str, Any]:
    return {"sortindex": 1, "created": "2026-02-20 10:00:00", "phonenumber": "0400000000", "isvalid": True,
            "membershipid": f"M-{name}", "pricepaid": "$5.00", "pendingApproval": "0",
            "membershiptype": " Member ", "paymentMethod": "card", "responses": {"Degree": "CompSci"},
            "fullname": name, "updated": "2026-02-20 10:00:00", "membershipUserId": 7,
            "manualApprovalRequired": False, "email": email}


# --- permissions ---

async def test_rubric_commands_need_their_permission(soc):
    cog = Rubric(soc.bot)
    with pytest.raises(PermissionError):
        await invoke(cog.setup, FakeInteraction(soc.bot, soc.member), session_id="s", society_id="1")
    with pytest.raises(PermissionError):
        await invoke(Event(soc.bot).archive_event_, FakeInteraction(soc.bot, soc.member), event_id="1")
    assert await database.rubrics.get_by_id(soc.guild.id) is None


async def test_commands_ask_for_setup_first(soc, rubric_api):
    cog = Rubric(soc.bot)
    for command, kwargs in [(cog.setup_membership, dict()),
                            (cog.schedule_membership, dict(channel=soc.general)),
                            (cog.update_membership, {}), (cog.display_membership, {}),
                            (Grant(soc.bot).grants, {}), (transactions_cog(soc).list_settlements, {}), (transactions_cog(soc).settlement, dict(settlement_id=1)),
                            (cog.list_merch, {}), (cog.merch_orders, {}), (cog.export_members, {}),
                            (Event(soc.bot).archive_event_, dict(event_id="1")),
                            (Event(soc.bot).publish_event, dict(location="a"))]:
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(command, itx, **kwargs)
        assert "Please setup rubric first" in itx.text(), command.name
    assert rubric_api.calls == []


# --- setup ---

async def test_setup_new_society_drops_old_cache(soc):
    from database.rubric import MembershipCache
    await database.membership_cache.update_by_id(soc.guild.id, MembershipCache(_id=soc.guild.id, fetched_at=datetime.now()))
    await set_up_rubric(soc.guild.id, title="Old title")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).setup, itx, session_id="new-session", society_id="99")
    assert "is set up" in itx.text() and itx.last.ephemeral
    config = await database.rubrics.get_by_id(soc.guild.id)
    assert config is not None and (config.session_id, config.society_id) == ("new-session", "99")
    assert config.title == "Old title"
    assert await database.membership_cache.get_by_id(soc.guild.id) is None


async def test_setup_swapping_expired_session_keeps_everything_else(soc):
    from database.rubric import MembershipCache
    await database.membership_cache.update_by_id(soc.guild.id, MembershipCache(_id=soc.guild.id, fetched_at=datetime.now()))
    await set_up_rubric(soc.guild.id, title="Members", content="%d members", channel_id=5, message_id=6,
                        cron_time="0 9 * * *")
    await invoke(Rubric(soc.bot).setup, FakeInteraction(soc.bot, soc.exec), session_id="fresh", society_id="42")
    config = await database.rubrics.get_by_id(soc.guild.id)
    assert config is not None and config.session_id == "fresh"
    assert (config.title, config.content, config.channel_id, config.message_id, config.cron_time) == (
        "Members", "%d members", 5, 6, "0 9 * * *")
    assert await database.membership_cache.get_by_id(soc.guild.id) is not None  # same society, cache still valid


@pytest.mark.parametrize("reply, shown", [
    ("https://mysoc.hellorubric.com", "https://mysoc.hellorubric.com"),
    ("mysoc.hellorubric.com", "https://mysoc.hellorubric.com"),
    (None, "hasn't set a membership link"),
])
async def test_membership_url(soc, rubric_api, reply, shown):
    await set_up_rubric(soc.guild.id)
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "1", "membershipurl": reply}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).membership_url, itx)
    assert shown in itx.text()


async def test_setup_rejects_non_numeric_society_id(soc):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).setup, itx, session_id="s", society_id="abc")
    assert "must be a number" in itx.text()
    assert await database.rubrics.get_by_id(soc.guild.id) is None


# --- membership display ---

async def test_setup_membership_saves_display(soc):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(Rubric(soc.bot).setup_membership, itx, MEMBERSHIP, title="Members", content="We have", color="#ff0000")
    assert "Rubric membership is set up" in itx.text()
    config = await database.rubrics.get_by_id(soc.guild.id)
    assert config is not None and (config.title, config.content, config.color) == ("Members", "We have %d", 0xff0000)


async def test_setup_membership_rejects_bad_colour(soc):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(Rubric(soc.bot).setup_membership, itx, MEMBERSHIP, title="Members", content="%d members", color="blurple-ish")
    assert "valid colour" in itx.text()
    config = await database.rubrics.get_by_id(soc.guild.id)
    assert config is not None and config.content == ""


async def test_schedule_membership_posts_and_schedules(soc, rubric_api):
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "321"}
    await set_up_rubric(soc.guild.id, title="Members", content="%d members")
    cog = Rubric(soc.bot)
    for _ in range(2):  # rescheduling replaces the job
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(cog.schedule_membership, itx, channel=soc.general, cron_time="0 9 * * 1")
        assert "display updated" in itx.text()
    assert [s.embed.description for s in soc.general.sent if s.embed] == ["321 members", "321 members"]
    config = await database.rubrics.get_by_id(soc.guild.id)
    assert config is not None
    assert (config.channel_id, config.message_id, config.cron_time) == (
        soc.general.id, list(soc.general.messages)[-1], "0 9 * * 1")
    assert [job.id for job in cog.scheduler.get_jobs()] == [str(soc.guild.id)]
    assert rubric_api.called(MEMBERSHIP_COUNT)[0]["sessionid"] == "sess-123"


async def test_schedule_membership_errors(soc, rubric_api):
    cog = Rubric(soc.bot)
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.schedule_membership, itx, channel=soc.general)
    assert "setup rubric membership first" in itx.text()

    await set_up_rubric(soc.guild.id, content="%d members")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.schedule_membership, itx, channel=soc.general, cron_time="every day")
    assert "Invalid cron time" in itx.text()

    # rubric down, tell the user instead of leaving the command thinking forever
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.schedule_membership, itx, channel=soc.general)
    assert "503" in itx.text()
    assert soc.general.sent == [] and cog.scheduler.get_jobs() == []


async def test_update_membership_edits_posted_message(soc, rubric_api, monkeypatch):
    monkeypatch.setattr(soc.bot, "fetch_guild", lambda gid: _async(soc.bot.get_guild(gid)), raising=False)
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "10"}
    await set_up_rubric(soc.guild.id, content="%d members")
    cog = Rubric(soc.bot)
    await invoke(cog.schedule_membership, FakeInteraction(soc.bot, soc.exec), channel=soc.general)

    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "11"}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.update_membership, itx)
    assert "membership updated" in itx.text()
    assert soc.general.sent[-1].kind == "message_edit" and soc.general.sent[-1].embed.description == "11 members"  # type: ignore[union-attr]

    # scheduled job runs the same method w/ the config it was scheduled with
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "12"}
    job = cog.scheduler.get_job(str(soc.guild.id))
    await job.func(*job.args)
    assert soc.general.sent[-1].embed.description == "12 members"  # type: ignore[union-attr]


async def test_update_membership_when_nothing_is_posted(soc, rubric_api, monkeypatch):
    monkeypatch.setattr(soc.bot, "fetch_guild", lambda gid: _async(soc.bot.get_guild(gid)), raising=False)
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "10"}
    await set_up_rubric(soc.guild.id, content="%d members")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).update_membership, itx)
    assert "membership schedule" in itx.text() and "updated" not in itx.text()


async def test_update_membership_rubric_down(soc, rubric_api, monkeypatch):
    monkeypatch.setattr(soc.bot, "fetch_guild", lambda gid: _async(soc.bot.get_guild(gid)), raising=False)
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "10"}
    await set_up_rubric(soc.guild.id, content="%d members")
    cog = Rubric(soc.bot)
    await invoke(cog.schedule_membership, FakeInteraction(soc.bot, soc.exec), channel=soc.general)
    rubric_api.responses[MEMBERSHIP_COUNT] = 500
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.update_membership, itx)
    assert "500" in itx.text()


async def test_display_membership_posts_here_and_answers(soc, rubric_api):
    rubric_api.responses[MEMBERSHIP_COUNT] = {"activemembers": "77"}
    await set_up_rubric(soc.guild.id, title="Members", content="%d members")
    itx = FakeInteraction(soc.bot, soc.exec, channel=soc.general)
    await invoke(Rubric(soc.bot).display_membership, itx)
    assert soc.general.sent[-1].embed.description == "77 members"  # type: ignore[union-attr]
    assert itx.log, "the deferred interaction never got an answer"


async def test_display_membership_rubric_unsuccessful(soc, rubric_api):
    rubric_api.responses[MEMBERSHIP_COUNT] = {"success": False, "error": "Invalid sessionid"}
    await set_up_rubric(soc.guild.id, content="%d members")
    itx = FakeInteraction(soc.bot, soc.exec, channel=soc.general)
    await invoke(Rubric(soc.bot).display_membership, itx)
    assert "Invalid sessionid" in itx.text() and soc.general.sent == []


# --- money ---

SETTLEMENTS = {
    "dynamicCards": [{"title": "Total paid out", "value": "$1,250.00"}],
    "fundingsummary": [{"title": "Activity grant", "granttype": "ACTIVITY", "totalgrant": "$1,000.00",
                        "totalclaimgrant": "$400.00", "totalpaid": "$300.00", "remainingBalance": "$600.00",
                        "percentageused": 40}],
    "allSettlements": [
        {"settlementid": 11, "settlementtype": "Tickets", "finalamount": "$1,000.50", "settlementdesc": "O-Week",
         "created": "2026-03-01", "reference": "REF1"},
        {"settlementid": 12, "settlementtype": "Merch", "finalamount": "$249.50", "settlementdesc": "Hoodies",
         "created": "2026-04-01", "reference": "REF2"}],
}


async def test_grants(soc, rubric_api):
    rubric_api.responses["getSocietyPortalSettlementList"] = SETTLEMENTS
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).grants, itx)
    text = itx.text()
    assert "Total paid out\n$1,250.00" in text
    assert "Activity grant (ACTIVITY)" in text and "remaining $600.00 (40% used)" in text


async def test_grants_empty_and_rubric_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).grants, itx)
    assert "getSocietyPortalSettlementList: 503" in itx.text()

    rubric_api.responses["getSocietyPortalSettlementList"] = {}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Grant(soc.bot).grants, itx)
    assert "No grants." in itx.text()


async def test_settlements_lists_with_total(soc, rubric_api):
    rubric_api.responses["getSocietyPortalSettlementList"] = SETTLEMENTS
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).list_settlements, itx)
    text = itx.text()
    assert "Total $1,250.00" in text
    assert "Tickets $1,000.50 (ID 11)" in text and "Hoodies\n2026-04-01, ref REF2" in text


async def test_settlements_empty_and_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).list_settlements, itx)
    assert "503" in itx.text()
    rubric_api.responses["getSocietyPortalSettlementList"] = {"allSettlements": []}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).list_settlements, itx)
    assert "No Results" in itx.text()


async def test_settlement_downloads_breakdown(soc, rubric_api):
    rubric_api.responses["getSocietyPortalSettlementDetail"] = {
        "settlementtype": "Tickets", "finalamount": "$1,000.50", "societyname": "Test Society",
        "allSettlements": [{"item": "Ticket", "amount": "$10.00"}, {"item": "Fee", "amount": "-$0.50"}]}
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).settlement, itx, settlement_id=11)
    assert "**Tickets $1,000.50** for Test Society, 2 lines." in itx.text()
    [file] = itx.files()
    assert file.filename == "Settlement 11.xlsx"
    assert list(excel(file)["item"]) == ["Ticket", "Fee"]
    assert rubric_api.called("getSocietyPortalSettlementDetail")[0]["sid"] == 11


async def test_settlement_without_lines_and_bad_id(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    rubric_api.responses["getSocietyPortalSettlementDetail"] = {"settlementtype": "Merch", "finalamount": "$0"}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).settlement, itx, settlement_id=5)
    assert "0 lines" in itx.text() and itx.files() == []

    rubric_api.responses["getSocietyPortalSettlementDetail"] = {"success": False, "error": "Settlement not found"}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).settlement, itx, settlement_id=999)
    assert "Settlement not found" in itx.text()


# --- merch ---

async def test_merch_lists_items(soc, rubric_api):
    rubric_api.responses["getMerchListings"] = {"items": [
        {"name": "Hoodie", "price": "$45", "sold": 12, "stock": 3, "purchaseurl": "https://rubric/hoodie"},
        {"name": "Cap", "price": "$15", "hidden": True}]}
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).list_merch, itx)
    text = itx.text()
    assert "Hoodie $45\nSold 12, stock 3\n[Buy](https://rubric/hoodie)" in text
    assert "Cap $15 (hidden)" in text


async def test_merch_rubric_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).list_merch, itx)
    assert "getMerchListings: 503" in itx.text()


async def test_merch_orders_download(soc, rubric_api):
    rubric_api.responses["getMerchOrders"] = {"orders": [
        {"name": "Ash", "item": "Hoodie", "collected": True}, {"name": "Bo", "item": "Cap", "collected": False}]}
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).merch_orders, itx)
    assert "2 orders, 1 not collected." in itx.text() and itx.last.ephemeral
    [file] = itx.files()
    assert list(excel(file)["name"]) == ["Ash", "Bo"]


async def test_merch_orders_empty_and_down(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    cog = Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.merch_orders, itx)
    assert "503" in itx.text()
    rubric_api.responses["getMerchOrders"] = {"orders": []}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.merch_orders, itx)
    assert "No merch orders." in itx.text() and itx.files() == []


# --- members ---

async def test_export_members(soc, rubric_api):
    rubric_api.responses["getSocietyPortalMembershipList"] = {"allMemberships": [
        membership("Ash Ketchum", "z1234567@unsw.edu.au"), membership("Bo Peep", "bo@example.com")]}
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Rubric(soc.bot).export_members, itx, status="expired")
    assert "2 expired members." in itx.text()
    [file] = itx.files()
    assert file.filename == "Members (expired).xlsx"
    sheet = excel(file)
    assert list(sheet["Name"]) == ["Ash Ketchum", "Bo Peep"]
    assert list(sheet["Type"]) == ["Member", "Member"] and list(sheet["Degree"]) == ["CompSci", "CompSci"]
    assert rubric_api.called("getSocietyPortalMembershipList")[0]["viewFilter"] == "expired"


async def test_export_members_errors(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    cog = Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.export_members, itx)
    assert "Couldn't fetch members" in itx.text() and itx.files() == []
    # rubric changed its response shape
    rubric_api.responses["getSocietyPortalMembershipList"] = {"memberships": []}
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.export_members, itx)
    assert "Couldn't fetch members" in itx.text()


# --- events ---

async def test_archive_event(soc, rubric_api):
    rubric_api.responses["archiveEvent"] = {}
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).archive_event_, itx, event_id="555")
    assert "Archived event 555." in itx.text()
    assert rubric_api.called("archiveEvent")[0]["eventid"] == 555


async def test_archive_event_errors(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).archive_event_, itx, event_id="not-a-number")
    assert "Couldn't archive" in itx.text() and rubric_api.calls == []
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).archive_event_, itx, event_id="555")
    assert "Couldn't archive" in itx.text() and "503" in itx.text()


def _future(days: int, hour: int = 18) -> str:
    return (datetime.now() + timedelta(days=days)).strftime(f"%Y-%m-%d {hour}:00")


async def test_publish_event_links_content_request(soc, rubric_api):
    arc_event_form(rubric_api)
    rubric_api.responses[SUBMIT_EVENT] = {"communicateeventid": "9001", "eventid": "9001"}
    await set_up_rubric(soc.guild.id)
    now = datetime.now()
    request = ContentRequest(guild_id=soc.guild.id, submitter_id=soc.member.id, event_name="Games Night",
                             start=now, location="Library", key_points="games", deadline=now)
    await database.content_requests.insert(request)

    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values=EVENT_MODAL | {
        "Event name": " Games Night ", "Description": "Board <games>", START: _future(10), END: _future(10, 21)})
    await invoke(Event(soc.bot).publish_event, itx, location="a", content_request=request.id)
    assert "Drafted **Games Night** (ID 9001)." in itx.text() and "event_manage?eventId=9001" in itx.text()
    assert "/event prepare 9001" in itx.text()

    [details] = rubric_api.called(SUBMIT_EVENT)
    assert (details["eventName"], details["draft"], details["isPrivate"], details["metaFormResponseUUID"], details["action"]) == (
        "Games Night", True, 0, "form-uuid", "create")
    assert base64.b64decode(details["description"]).decode() == "<p>Board &lt;games&gt;</p>"
    [form] = rubric_api.called("submitFormResponse")
    answered = {q["questionId"]: q["responses"] for q in form["questions"] if "responses" in q}
    assert form["draft"] is True and answered["43645"][0]["value"] == "12.50" and answered["43556"][0]["optionId"] == "29904"
    assert details["eventStartDate"].endswith("18:00:00") and details["eventEndDate"].endswith("21:00:00")
    saved = await database.content_requests.get(soc.guild.id, request.id)
    assert saved is not None and (saved.rubric_event_id, saved.status) == ("9001", "IN_PROGRESS")
    assert (await recent_events(soc.guild.id))[0] == ("Games Night", "9001")
    [entry] = await database.audit.recent(soc.guild.id)
    assert (entry.action, entry.entity_type, entry.entity_id, entry.user_id) == (
        "CREATE", "rubric_event", "9001", soc.exec.id)


async def test_submit_event_timeout_keeps_the_arc_form(monkeypatch):
    import utils.society.rubric as rubric
    rescinded = []

    async def submit_form(*_args, **_kwargs):
        return "form-uuid"

    async def lost(*_args, **_kwargs):
        raise rubric.RubricUnreachable("timed out")

    async def rescind(*args):
        rescinded.append(args)
    monkeypatch.setattr(rubric, "submit_form", submit_form)
    monkeypatch.setattr(rubric, "__api_fetch", lost)
    monkeypatch.setattr(rubric, "rescind_submission", rescind)
    with pytest.raises(rubric.RubricMaybeSaved):
        await rubric.submit_event("s", "1", "Games", "", "Library", datetime(2026, 1, 1, 18), datetime(2026, 1, 1, 21),
                                  False, True, "Social", 1, {})
    assert rescinded == []  # event might exist, its arc form has to stay


def test_arc_event_answers_skip_hidden_questions():
    answers = arc_event_answers("Arc Sport", "Online Only", "On-Campus", True, Decimal("1"), Decimal("2"))
    assert answers == {"43643": "Arc Sport", "44141": "Online Only", "44142": "Yes"}


async def test_publish_event_rejects_bad_amounts(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values=EVENT_MODAL | {
        "Anticipated income ($)": "lots", START: _future(3), END: _future(3, 20)})
    await invoke(Event(soc.bot).publish_event, itx, location="a")
    assert "dollar amounts" in itx.text() and rubric_api.calls == []


async def test_publish_event_rejects_bad_times(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values={START: "tomorrow", END: _future(2)})
    await invoke(Event(soc.bot).publish_event, itx, location="a")
    assert "isn't `YYYY-MM-DD HH:MM`" in itx.text()
    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values={START: _future(2, 20), END: _future(2, 19)})
    await invoke(Event(soc.bot).publish_event, itx, location="a")
    assert "must end after it starts" in itx.text()
    assert rubric_api.calls == []


async def test_publish_event_rubric_refuses(soc, rubric_api):
    await set_up_rubric(soc.guild.id)
    Rubric(soc.bot)
    values = EVENT_MODAL | {START: _future(3), END: _future(3, 20)}
    arc_event_form(rubric_api)
    rubric_api.responses[SUBMIT_EVENT] = {"success": False, "error": "Missing tickets"}
    rubric_api.responses["archiveSubmission"] = {}
    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values=values)
    await invoke(Event(soc.bot).publish_event, itx, location="a")
    assert "Rubric refused the event" in itx.text() and "Missing tickets" in itx.text()
    assert [d["uuid"] for d in rubric_api.called("archiveSubmission")] == ["form-uuid"]
    # success but no event id back
    rubric_api.responses[SUBMIT_EVENT] = {}
    itx = FakeInteraction(soc.bot, soc.exec, press=["Continue"], modal_values=values)
    await invoke(Event(soc.bot).publish_event, itx, location="a")
    assert "Rubric refused the event" in itx.text()
    assert not await recent_events(soc.guild.id)


async def _async(value):
    if value is None:
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Guild")  # type: ignore[arg-type]
    return value


def test_fake_text_channel_is_messageable():
    # display_membership refuses non messageable channels, make sure the fake isnt refused for the wrong reason
    from discord.abc import Messageable
    assert isinstance(FakeTextChannel(), Messageable)


async def test_disabled_membership_cache_is_a_noop():
    from database.rubric import MembershipCache, MembershipRedisCache
    cache = MembershipRedisCache(None)
    await cache.update_by_id(1, MembershipCache(_id=1, fetched_at=datetime.now()))
    await cache.delete_by_id(1)
    assert await cache.get_by_id(1) is None


async def test_unreachable_membership_cache_is_a_noop():
    from database.rubric import MembershipCache, MembershipRedisCache
    from redis.exceptions import ConnectionError as RedisConnectionError

    class DownRedis:
        async def get(self, *a, **k): raise RedisConnectionError("down")
        set = delete = get

    cache = MembershipRedisCache(DownRedis())  # type: ignore[arg-type]
    await cache.update_by_id(1, MembershipCache(_id=1, fetched_at=datetime.now()))
    await cache.delete_by_id(1)
    assert await cache.get_by_id(1) is None


# --- cron weekdays (crontab counts from sunday, apscheduler from monday) ---

@pytest.mark.parametrize("field, days", [("1-5", "mon,tue,wed,thu,fri"), ("*/2", "sun,tue,thu,sat"),
                                         ("0,7", "sun"), ("mon-fri", "mon-fri"), ("*", "*")])
def test_cron_weekdays(field, days):
    from cogs.society.rubric import cron_weekdays
    assert cron_weekdays(field) == days


@pytest.mark.parametrize("field", ["6-0", "8", "1-9"])
def test_cron_weekdays_rejects(field):
    from cogs.society.rubric import cron_weekdays
    with pytest.raises(ValueError):
        cron_weekdays(field)


def test_cron_trigger_fires_on_crontab_weekday():
    from cogs.society.rubric import cron_trigger
    from utils.society.portal import TZ
    sunday = datetime(2030, 3, 3, 10, tzinfo=TZ)
    assert sunday.weekday() == 6
    assert cron_trigger("0 9 * * 1").get_next_fire_time(None, sunday).weekday() == 0  # monday, not tuesday
    assert cron_trigger("0 9 * * 0").get_next_fire_time(None, sunday).date() == datetime(2030, 3, 10).date()
