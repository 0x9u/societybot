import time
import io
from datetime import timedelta
from types import SimpleNamespace

import aiohttp
import discord
import pytest

from cogs.society.exec import Exec
from utils.society.portal import location_autocomplete
from tests.society.harness import invoke_modal, transactions_cog
from cogs.society.requests import Requests
from database import database
from database.portal import BankAccount, ExecDetails
from cogs.society.member import Member
from database.rubric import RubricConfig
from tests.society.test_rubric_commands import set_up_rubric
from tests.society.harness import FakeInteraction, FakeMember, FakeThread, invoke
from utils.permissions import PermissionError
from utils.society.portal import now
from utils.society.rubric import RubricAPIError, RubricMaybeSaved, MAYBE_SAVED


class FakeAttachment:
    def __init__(self, filename="poster.pdf", content_type="application/pdf", data=b"%PDF-1.4"):
        self.filename, self.content_type, self.size, self.url = filename, content_type, len(data), f"https://cdn/{filename}"
        self._data = data

    async def read(self):
        return self._data

    async def to_file(self):
        return discord.File(io.BytesIO(self._data), filename=self.filename)


def fmt(dt) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


async def configure(soc, reminders=False, exec_channel=True):
    await invoke(Exec(soc.bot).set_channels, FakeInteraction(soc.bot, soc.exec),
                 exec_channel=soc.exec_channel if exec_channel else None, events_channel=soc.events_channel,
                 events_role=soc.member_role, reminders=reminders)


CONTENT_FIELDS = {"event_name", "start", "end", "deadline", "key_points", "notes"}
ROOM_FIELDS = {"event_name", "date", "start_time", "end_time", "description", "room_requirements", "external_guests",
               "sponsorship", "ticketing", "other_clubs", "flexible_dates", "repeating", "safety_officer_name",
               "safety_officer_zid", "safety_officer_phone", "event_type", "max_attendees", "location", "campus",
               "external_guest_count", "loud_music"}
DETAILS = {"full_name", "zid", "phone", "position"}


async def submit_content(soc, cog, user=None, **kwargs):
    soon = now() + timedelta(days=20)
    args = dict(event_name="Games Night", start=fmt(soon), location="Quad", key_points="Free pizza",
                deadline=fmt(soon - timedelta(days=10)))
    itx = FakeInteraction(soc.bot, user or soc.member)
    await invoke_modal(cog.content, itx, CONTENT_FIELDS, **(args | kwargs))
    return itx


async def only(collection):
    items = await collection.get_all()
    assert len(items) == 1, items
    return items[0]


@pytest.fixture(autouse=True)
def writable_thread_parent(monkeypatch):
    # harness gap, Thread.parent is a read only property so FakeThread.__init__ cant set it
    monkeypatch.setattr(FakeThread, "parent", None)


@pytest.fixture
async def cog(soc):
    return Requests(soc.bot)  # no cog_load, so the reminder scheduler never starts


# --- set_portfolio_role ---

async def test_set_portfolio_role_needs_portfolio_then_sets_and_clears(soc, cog):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).set_portfolio_role, itx, portfolio="Socials", role=soc.member_role)
    assert "portfolio create Socials" in itx.text()

    await database.society.create_portfolio(soc.guild.id, "Socials")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).set_portfolio_role, itx, portfolio="Socials", role=soc.member_role)
    assert soc.member_role.mention in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and society.portfolio_roles == {"Socials": soc.member_role.id}

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(transactions_cog(soc).set_portfolio_role, itx, portfolio="Socials", role=None)
    assert "cleared the role for Socials" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and "Socials" not in society.portfolio_roles


async def test_permissioned_commands_deny_members(soc, cog):
    for command in (transactions_cog(soc).set_portfolio_role, cog.content_status, cog.room_status, cog.room_accept, cog.print_action):
        with pytest.raises(PermissionError):
            await invoke(command, FakeInteraction(soc.bot, soc.member))


from modals.society import meeting_form  # noqa: E402
from modals.society.event_form import DRAFT_SECONDS, _drafts  # noqa: E402


# --- panels ---

async def test_queue_panel_denies_people_without_the_team_permission(soc, cog):
    from cogs.society.requests import QueuePanel
    await submit_content(soc, cog)
    itx = FakeInteraction(soc.bot, soc.member)
    await QueuePanel(cog)._open(itx, "content")
    assert "don't have perms" in itx.text()


async def test_panel_counts_and_actions_follow_status(soc, cog):
    from cogs.society.requests import QueueBrowser, QueuePanel
    await submit_content(soc, cog)
    panel = QueuePanel(cog)
    await panel.set_counts(soc.guild.id)
    assert (panel.content_queue.label, panel.prints_queue.label) == ("Content (1)", "Prints (0)")

    request = await only(database.content_requests)
    browser = QueueBrowser(cog, "content", [request])
    labels = [c.label for c in browser.children]
    assert "Submitted" not in labels and "Completed" in labels and "Next" not in labels
    assert browser.embed().footer.text == f"Request {request.id} · 1 of 1"

    await database.content_requests.delete(soc.guild.id, request.id)
    empty = QueueBrowser(cog, "prints", [])
    assert empty.children == [] and empty.embed().description == "nothing waiting"


async def test_queue_button_ignores_a_second_press_while_working(soc, cog):
    from types import SimpleNamespace
    from discord.ui import Button
    from cogs.society.requests import QueueBrowser
    calls = []
    browser = QueueBrowser(cog, "prints", [])

    async def run(_cog, _itx):
        calls.append(browser.busy)
        await second(FakeInteraction(soc.bot, soc.exec))
    pressed = Button(label="Approve")
    browser.add_item(pressed)
    second = browser._runner(pressed, SimpleNamespace(callback=run), ())
    await browser._runner(pressed, SimpleNamespace(callback=run), ())(FakeInteraction(soc.bot, soc.exec))
    assert calls == [True] and browser.busy is False


async def test_arc_approved_only_offered_once_sent_to_arc(soc, cog):
    from types import SimpleNamespace
    from cogs.society.requests import QueueBrowser
    browser = QueueBrowser(cog, "rooms", [])
    labels = lambda status: [a[0] for a in browser.actions(SimpleNamespace(id="x", status=status))]  # noqa: E731
    assert "Arc approved" not in labels("SUBMITTED") and "Send to Arc" in labels("SUBMITTED")
    assert "Arc approved" in labels("SUBMITTED_TO_ARC") and "Send to Arc" not in labels("SUBMITTED_TO_ARC")


# --- content ---

async def test_content_submit_warns_when_there_is_nowhere_to_post(soc, cog):
    itx = await submit_content(soc, cog)
    assert "submitted" in itx.text() and "`/exec set_channels`" in itx.text() and "couldn't ping the exec channel" in itx.text()
    await configure(soc)
    itx = await submit_content(soc, cog, event_name="Second")
    assert "submitted" in itx.text() and ":warning:" not in itx.text()


async def test_content_submit_posts_to_exec_and_events(soc, cog):
    await configure(soc)
    itx = await submit_content(soc, cog, rubric_event=True)
    request = await only(database.content_requests)
    assert f"`{request.id}` submitted" in itx.text()
    assert (request.submitter_id, request.event_name, request.status, request.rubric_required) == (
        soc.member.id, "Games Night", "SUBMITTED", True)

    titles = [s.embed.title for s in soc.exec_channel.sent if s.embed]
    assert titles == ["New content request: Games Night", "Needs a rubric event: Games Night"]
    # forum post + thread recorded on the request
    assert len(soc.events_channel.threads_made) == 1
    thread = soc.events_channel.threads_made[0]
    assert soc.member_role.mention in (thread.sent[0].content or "")
    # event name is member written, it must not be able to ping anyone else
    mentions = thread.sent[0].allowed_mentions
    assert mentions.everyone is False and [r.id for r in mentions.roles] == [soc.member_role.id]
    assert [u.id for u in mentions.users] == [soc.member.id]
    assert (request.channel_id, request.thread_id, request.message_id) == (
        soc.events_channel.id, thread.id, next(iter(thread.messages)))
    audit = await database.audit.recent(soc.guild.id)
    assert any(a.entity_type == "content_request" and a.action == "CREATE" for a in audit)


async def test_content_rejects_bad_input(soc, cog):
    itx = await submit_content(soc, cog, start="tomorrow")
    assert "isn't `YYYY-MM-DD HH:MM`" in itx.text()
    itx = await submit_content(soc, cog, start="2030-01-02 10:00", end="2030-01-01 10:00")
    assert "ends before it starts" in itx.text()
    itx = await submit_content(soc, cog, portfolio="Nope")
    assert "/transactions portfolio create Nope" in itx.text()
    assert await database.content_requests.get_all() == []


async def test_content_works_without_channels(soc, cog):
    itx = await submit_content(soc, cog)
    assert "submitted" in itx.text()
    request = await only(database.content_requests)
    assert request.thread_id is None


async def test_content_policy_cancel_saves_nothing(soc, cog):
    await database.portal.upsert_fields(soc.guild.id, {"policies": {"CONTENT": ["Give us two weeks"]}})
    soon = now() + timedelta(days=20)
    itx = FakeInteraction(soc.bot, soc.member, press=["Continue", "cancel"])
    await invoke_modal(cog.content, itx, CONTENT_FIELDS, event_name="Games Night", start=fmt(soon), location="Quad",
                 key_points="Free pizza", deadline=fmt(soon))
    assert "Give us two weeks" in itx.text() and "cancelled, nothing submitted" in itx.text()
    assert await database.content_requests.get_all() == []

    await submit_content(soc, cog)  # green button agrees
    await only(database.content_requests)


async def test_content_list_scopes_to_submitter(soc, cog):
    await submit_content(soc, cog, event_name="Member's event")
    await submit_content(soc, cog, user=soc.exec, event_name="Exec's event")

    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_content, mine)
    assert "Member's event" in mine.text() and "Exec's event" not in mine.text()

    everyone = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_content, everyone)
    assert "Member's event" in everyone.text() and "Exec's event" in everyone.text()


async def test_content_status_transitions_and_notifies(soc, cog):
    await configure(soc)
    await submit_content(soc, cog)
    request = await only(database.content_requests)
    thread = soc.events_channel.threads_made[0]

    for status in ("ASSIGNED", "IN_PROGRESS", "COMPLETED"):
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(cog.content_status, itx, request_id=request.id, status=status)
        assert "status set to" in itx.text()
    updated = await database.content_requests.get(soc.guild.id, request.id)
    assert updated is not None and updated.status == "COMPLETED"
    assert len(soc.member.dms) == 3 and "completed" in (soc.member.dms[-1].embed.description or "")
    # forum post edited in place plus a note in its thread, no second post
    assert len(soc.events_channel.threads_made) == 1
    assert any(s.kind == "message_edit" and s.embed and s.embed.title == "[Completed] Games Night" for s in thread.sent)
    assert "status changed to **completed**" in (thread.sent[-1].content or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_status, itx, request_id="missing", status="COMPLETED")
    assert "request not found" in itx.text()


async def test_content_deliver(soc, cog):
    await configure(soc)
    await submit_content(soc, cog)
    request = await only(database.content_requests)
    thread = soc.events_channel.threads_made[0]

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_deliver, itx, request_id=request.id)
    assert "give a banner, a blurb, or both" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_deliver, itx, request_id=request.id,
                 banner=FakeAttachment("banner.png", "image/png"), blurb="  Come along!  ")
    assert "content delivered" in itx.text()
    updated = await database.content_requests.get(soc.guild.id, request.id)
    assert updated is not None and updated.banner_done and updated.finished_blurb == "Come along!"
    assert any(f.filename == "banner.png" for s in thread.sent for f in s.files)
    assert "the banner and the blurb" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_deliver, itx, request_id="missing", blurb="x")
    assert "request not found" in itx.text()


async def test_content_link_rubric(soc, cog, monkeypatch):
    await submit_content(soc, cog)
    request = await only(database.content_requests)

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_link_rubric, itx, request_id=request.id, event_id="42")
    assert "rubric isn't set up" in itx.text()

    await database.rubrics.insert(RubricConfig(_id=soc.guild.id, session_id="sess", society_id="soc"))
    calls = []

    async def fake_fetch(session_id, society_id, event_id):
        calls.append((session_id, society_id, event_id))
        if event_id == 13:
            raise RubricAPIError("nope")
        return SimpleNamespace(event_name="Rubric Games Night", society_id="soc")
    monkeypatch.setattr("cogs.society.requests.fetch_specific_event", fake_fetch)

    for bad in ("abc", "13"):
        itx = FakeInteraction(soc.bot, soc.exec)
        await invoke(cog.content_link_rubric, itx, request_id=request.id, event_id=bad)
        assert "not a valid event id" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_link_rubric, itx, request_id="missing", event_id="42")
    assert "request not found" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.content_link_rubric, itx, request_id=request.id, event_id="42")
    assert "linked rubric event Rubric Games Night" in itx.text()
    assert calls[-1] == ("sess", "soc", 42)
    updated = await database.content_requests.get(soc.guild.id, request.id)
    assert updated is not None and (updated.rubric_event_id, updated.status) == ("42", "IN_PROGRESS")
    assert "rubric event 42" in (soc.member.dms[-1].embed.description or "")

    # a finished request keeps its status
    await database.content_requests.set_fields(soc.guild.id, request.id, {"status": "COMPLETED"})
    await invoke(cog.content_link_rubric, FakeInteraction(soc.bot, soc.exec), request_id=request.id, event_id="7")
    updated = await database.content_requests.get(soc.guild.id, request.id)
    assert updated is not None and (updated.rubric_event_id, updated.status) == ("7", "COMPLETED")


async def test_send_reminders_records_first_stage_then_pings(soc, cog):
    await configure(soc, reminders=True)
    await database.society.create_portfolio(soc.guild.id, "Socials")
    portfolio_role = soc.exec_role
    await database.society.set_portfolio_role(soc.guild.id, "Socials", portfolio_role.id)
    await submit_content(soc, cog, deadline=fmt(now() + timedelta(days=1)), portfolio="Socials")
    request = await only(database.content_requests)
    thread = soc.events_channel.threads_made[0]
    before = len(thread.sent)

    await cog.send_reminders()  # first stage seen is silent
    assert len(thread.sent) == before
    assert (await database.content_requests.get(soc.guild.id, request.id)).reminder_stage == 3  # type: ignore[union-attr]

    await cog.send_reminders()  # same stage, no double ping
    assert len(thread.sent) == before

    await database.content_requests.set_fields(soc.guild.id, request.id, {"reminder_stage": 1})
    await cog.send_reminders()
    assert len(thread.sent) == before + 1
    text = thread.sent[-1].content or ""
    assert text.startswith(portfolio_role.mention) and "Games Night" in text and "due tomorrow" in text
    mentions = thread.sent[-1].allowed_mentions
    assert mentions.everyone is False and mentions.users is False and [r.id for r in mentions.roles] == [portfolio_role.id]


async def test_send_reminders_skips_when_disabled(soc, cog):
    await configure(soc, reminders=False)
    await submit_content(soc, cog, deadline=fmt(now() + timedelta(days=1)))
    await cog.send_reminders()
    assert (await only(database.content_requests)).reminder_stage == -1


# --- room bookings ---

async def book_room(soc, cog, user=None, days=30, press=None, **kwargs):
    args = dict(event_name="Trivia", event_type="Social", date=(now() + timedelta(days=days)).strftime("%Y-%m-%d"),
                start_time="18:00", end_time="21:00", description="Quiz night", max_attendees=40,
                location="CATS_ROOM", room_requirements="Projector")
    user = user or soc.member
    await database.exec_details.save(ExecDetails(
        _id=soc.exec.id, full_name="Ash Ketchum", zid="z1234567", phone="0400000000"), soc.guild.id, "Events director")
    await database.bank_accounts.update_by_id(soc.member.id, BankAccount(
        _id=soc.member.id, account_name="Ash Ketchum", zid="z1234567", phone="0400000000", position="Events director"), upsert=True)
    itx = FakeInteraction(soc.bot, user, press=["Continue"] * 4 + press if press else None)
    await invoke_modal(cog.room_booking, itx, ROOM_FIELDS, **(args | kwargs))
    return itx


async def test_room_booking_cancel_then_submit(soc, cog):
    await configure(soc)
    itx = await book_room(soc, cog, press=["cancel"])
    assert "7 business days" in itx.text() and "cancelled, nothing submitted" in itx.text()
    assert await database.room_bookings.get_all() == [] and soc.exec_channel.sent == []

    itx = await book_room(soc, cog)
    booking = await only(database.room_bookings)
    assert f"`{booking.id}` submitted" in itx.text() and "arc might not get to it" not in itx.text()
    assert booking.preferred_location == "CATS_ROOM" and booking.status == "SUBMITTED"
    assert soc.exec_channel.sent[-1].embed.title == "New room booking: Trivia"  # type: ignore[union-attr]


async def test_room_booking_late_and_bad_date(soc, cog):
    await configure(soc)
    itx = await book_room(soc, cog, days=1)
    assert "arc might not get to it in time" in itx.text()
    assert "URGENT" in (soc.exec_channel.sent[-1].embed.description or "")  # type: ignore[union-attr]

    itx = await book_room(soc, cog, date="next week")
    assert "isn't `YYYY-MM-DD HH:MM`" in itx.text()
    assert len(await database.room_bookings.get_all()) == 1


async def test_room_list_scopes_to_submitter(soc, cog):
    await book_room(soc, cog, event_name="Member booking")
    await book_room(soc, cog, user=soc.exec, event_name="Exec booking")
    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_rooms, mine)
    assert "Member booking" in mine.text() and "Exec booking" not in mine.text()
    everyone = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_rooms, everyone)
    assert "Member booking" in everyone.text() and "Exec booking" in everyone.text()


async def test_room_booking_uses_saved_details_and_needs_them(soc, cog):
    await book_room(soc, cog)
    booking = await only(database.room_bookings)
    assert (booking.contact_name, booking.contact_zid, booking.club_position) == ("Ash Ketchum", "z1234567", "Events director")

    other = FakeMember(soc.guild, "Other Di")
    args = dict(event_name="T", event_type="S", date="2099-01-01", start_time="18:00", end_time="21:00", description="d",
                max_attendees=1, location="CATS_ROOM", room_requirements="r")
    itx = FakeInteraction(soc.bot, other)
    await invoke_modal(cog.room_booking, itx, ROOM_FIELDS, **args)
    assert "/member set_details" in itx.text()

    await invoke_modal(Member(soc.bot).set_details, FakeInteraction(soc.bot, other), DETAILS, full_name=" Di ", zid="7654321", phone="0400000000")
    await invoke_modal(cog.room_booking, FakeInteraction(soc.bot, other), ROOM_FIELDS, **args)
    booked = next(b for b in await database.room_bookings.get_all() if b.submitter_id == other.id)
    assert (booked.contact_name, booked.contact_zid, booked.club_position) == ("Di", "z7654321", "Member")


async def test_room_status_records_room(soc, cog):
    await book_room(soc, cog)
    booking = await only(database.room_bookings)

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_status, itx, request_id=booking.id, status="UNDER_REVIEW", room="K17 G01")
    assert "once arc approves the booking" in itx.text()
    assert (await database.room_bookings.get(soc.guild.id, booking.id)).status == "SUBMITTED"  # type: ignore[union-attr]

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_status, itx, request_id=booking.id, status="SUBMITTED_TO_ARC")
    assert "submitted to arc" in itx.text()
    updated = await database.room_bookings.get(soc.guild.id, booking.id)
    assert updated is not None and updated.submitted_to_arc_at is not None
    assert "submitted to arc" in (soc.member.dms[-1].embed.description or "")

    await invoke(cog.room_status, FakeInteraction(soc.bot, soc.exec), request_id=booking.id, status="COMPLETED", room=" Roundhouse ")
    updated = await database.room_bookings.get(soc.guild.id, booking.id)
    assert updated is not None and (updated.assigned_room, updated.status) == ("Roundhouse", "COMPLETED")
    assert "room: Roundhouse" in (soc.member.dms[-1].embed.description or "")

    sent = len(soc.member.dms)
    await invoke(cog.room_status, FakeInteraction(soc.bot, soc.exec), request_id=booking.id, status="COMPLETED")
    assert len(soc.member.dms) == sent  # same status, nothing to tell them

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_status, itx, request_id="missing", status="APPROVED")
    assert "booking not found" in itx.text()


async def test_room_booking_rejects_bad_answers(soc, cog):
    await configure(soc)
    for kwargs, message in ((dict(start_time="6pm"), "24h HH:MM"),
                            (dict(start_time="21:00", end_time="18:00"), "end time has to be after"),
                            (dict(external_guests="Speakers from Atlassian"), "how many external guests"),
                            (dict(max_attendees="lots"), "whole number"),
                            (dict(external_guest_count="some"), "whole number"),
                            (dict(safety_officer_name="Misty"), "safety officer's zID and phone")):
        _drafts.clear()  # a failed try is meant to prefill the next, here each case stands alone
        itx = await book_room(soc, cog, **kwargs)
        assert message in itx.text(), kwargs
    assert await database.room_bookings.get_all() == []


async def test_room_booking_zero_or_comma_counts(soc, cog):
    await configure(soc)
    await database.bank_accounts.update_by_id(soc.member.id, BankAccount(_id=soc.member.id, full_name="Cy", zid="z1234567", phone="0400000000", position="Member"), upsert=True)
    await book_room(soc, cog, external_guest_count="0", max_attendees="1,000")
    booking = await only(database.room_bookings)
    assert (booking.external_guest_count, booking.max_attendees) == (None, 1000)


async def test_failed_form_comes_back_filled_in_and_success_clears_it(soc):
    typed = dict(title="Weekly", date="soon", hours="1")
    first = meeting_form()
    await first.send(FakeInteraction(soc.bot, soc.exec, modal_values=typed))
    await first.fail("That date is wrong.")
    assert "That date is wrong." in first.submit_interaction.text() and "saved for 30 minutes" in first.submit_interaction.text()

    again = meeting_form()
    await again.send(FakeInteraction(soc.bot, soc.exec))
    assert again["title"] == "Weekly" and again["date"] == "soon"  # submitted without typing so no fail, draft gone

    blank = meeting_form()
    await blank.send(FakeInteraction(soc.bot, soc.exec))
    assert blank["title"] == ""


async def test_draft_expires(soc, monkeypatch):
    first = meeting_form()
    await first.send(FakeInteraction(soc.bot, soc.exec, modal_values=dict(title="Weekly", date="soon", hours="1")))
    await first.fail("Nope.")
    real = time.monotonic()
    monkeypatch.setattr("modals.society.event_form.time.monotonic", lambda: real + DRAFT_SECONDS + 1)
    late = meeting_form()
    await late.send(FakeInteraction(soc.bot, soc.exec))
    assert late["title"] == ""


async def test_room_accept_submits_arc_form_once(soc, cog, monkeypatch):
    await configure(soc)
    await book_room(soc, cog, event_type="Workshop", external_guests="Two speakers", external_guest_count=2)
    booking = await only(database.room_bookings)

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "/rubric setup" in itx.text()

    await database.rubrics.insert(RubricConfig(_id=soc.guild.id, session_id="sess", society_id="soc"))
    sent = []

    async def fake_submit(session_id, society_id, form_id, answers):
        sent.append(answers)
        if len(sent) == 1:
            raise RubricAPIError("Please answer mandatory questions (347387)")
        return "sub-uuid"
    monkeypatch.setattr("cogs.society.requests.submit_form", fake_submit)

    # exec can back out after seeing the details
    itx = FakeInteraction(soc.bot, soc.exec, press=["cancel"])
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "nothing sent to arc" in itx.text() and sent == []

    # failed submission leaves the booking open
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "347387" in itx.text()
    assert (await only(database.room_bookings)).status == "SUBMITTED"

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    updated = await only(database.room_bookings)
    assert (updated.status, updated.arc_submission_uuid) == ("SUBMITTED_TO_ARC", "sub-uuid")
    assert updated.submitted_to_arc_at is not None
    assert sent[-1]["347321"] == "Workshop" and sent[-1]["347340"] == "2" and sent[-1]["347305"] == "1234567"
    assert "sent it to arc" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "already" in itx.text() and len(sent) == 2


async def test_room_accept_keeps_submitted_when_rubric_drops_mid_submit(soc, cog, monkeypatch):
    await configure(soc)
    await book_room(soc, cog)
    booking = await only(database.room_bookings)
    await database.rubrics.insert(RubricConfig(_id=soc.guild.id, session_id="sess", society_id="soc"))

    async def lost(*_):
        raise RubricMaybeSaved(MAYBE_SAVED)
    monkeypatch.setattr("cogs.society.requests.submit_form", lost)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "check rubric" in itx.text()
    assert (await only(database.room_bookings)).status == "SUBMITTED_TO_ARC"  # not reset, so no second submit

async def test_room_accept_refuses_locations_not_on_arc_form(soc, cog):
    await configure(soc)
    await book_room(soc, cog, location="ROUNDHOUSE")
    booking = await only(database.room_bookings)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.room_accept, itx, request_id=booking.id)
    assert "book it manually" in itx.text()
    assert (await only(database.room_bookings)).status == "SUBMITTED"


# --- find_rooms ---

async def test_find_rooms(soc, cog, monkeypatch):
    seen = []

    async def fake_free_rooms(start, end, capacity, usage, side):
        seen.append((start, end, capacity, usage, side))
        return {"K-J17-G01": "Ainsworth G01", "K-E19-104": "Room 104"}
    monkeypatch.setattr("cogs.society.requests.fetch_free_rooms", fake_free_rooms)

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.find_rooms, itx, date="2030-03-04", start_time="18:00", end_time="20:00",
                 min_capacity=30, room_type="LCTR", campus_side="upper")
    assert "2 free rooms" in itx.text() and "Ainsworth G01" in itx.text() and "30+ people" in itx.text()
    start, end, *rest = seen[0]
    assert (end - start, rest) == (timedelta(hours=2), [30, "LCTR", "upper"])

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.find_rooms, itx, date="2030-03-04", start_time="20:00", end_time="18:00")
    assert "end time has to be after" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.find_rooms, itx, date="04/03/2030", start_time="18:00", end_time="20:00")
    assert "use YYYY-MM-DD and HH:MM" in itx.text()
    assert len(seen) == 1


async def test_find_rooms_handles_freerooms_down_and_empty(soc, cog, monkeypatch):
    async def down(*_):
        raise aiohttp.ClientConnectionError()
    monkeypatch.setattr("cogs.society.requests.fetch_free_rooms", down)
    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.find_rooms, itx, date="2030-03-04", start_time="18:00", end_time="20:00")
    assert "couldn't reach freerooms" in itx.text()

    async def none(*_):
        return {}
    monkeypatch.setattr("cogs.society.requests.fetch_free_rooms", none)
    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.find_rooms, itx, date="2030-03-04", start_time="18:00", end_time="20:00")
    assert "no rooms free for that whole slot" in itx.text()


# --- printing ---

async def request_print(soc, cog, user=None, file=None, press=None, **kwargs):
    args = dict(copies=10, pages=2, pickup=fmt(now() + timedelta(days=7)), colour="COLOUR")
    itx = FakeInteraction(soc.bot, user or soc.member, press=press)
    await invoke(cog.print_, itx, file=file or FakeAttachment(), **(args | kwargs))
    return itx


async def test_print_needs_exec_channel(soc, cog):
    itx = await request_print(soc, cog)
    assert "needs an exec channel" in itx.text()
    assert await database.print_requests.get_all() == []


async def test_print_bad_input(soc, cog):
    await configure(soc)
    itx = await request_print(soc, cog, file=FakeAttachment("poster.png", "image/png"))
    assert "PDF or Word" in itx.text()
    itx = await request_print(soc, cog, pickup="friday")
    assert "isn't `YYYY-MM-DD HH:MM`" in itx.text()
    assert await database.print_requests.get_all() == [] and soc.exec_channel.sent == []


async def test_print_cancel_then_submit(soc, cog):
    await configure(soc)
    itx = await request_print(soc, cog, press=["cancel"])
    assert "pick up from the Arc Front Desk" in itx.text() and "cancelled" in itx.text()
    assert await database.print_requests.get_all() == [] and soc.exec_channel.sent == []

    itx = await request_print(soc, cog)
    request = await only(database.print_requests)
    assert "est. $10.00" in itx.text()  # 10 copies × 2 pages × $0.50 A4 single colour
    assert str(request.cost) == "10.00" and request.status == "PENDING_APPROVAL"
    posted = soc.exec_channel.sent[-1]
    assert [f.filename for f in posted.files] == ["poster.pdf"]
    assert request.file_message_url == next(iter(soc.exec_channel.messages.values())).jump_url


@pytest.fixture
async def arc_print(soc, monkeypatch):
    await set_up_rubric(soc.guild.id)
    await database.exec_details.update_by_id(soc.exec.id, ExecDetails(
        _id=soc.exec.id, full_name="Ash Ketchum", zid="z1234567", phone="0400000000", position="Treasurer"), upsert=True)
    state = SimpleNamespace(sent=[], error=None)

    async def file(_bot, _url):
        return b"%PDF", "poster.pdf"

    async def upload(_data, _name):
        return "https://files/poster.pdf"

    async def submit(_session, _society, form_id, answers):
        if state.error:
            raise state.error
        state.sent.append((form_id, answers))
        return "print-uuid"
    monkeypatch.setattr("cogs.society.requests.exec_channel_file", file)
    monkeypatch.setattr("cogs.society.requests.upload_file", upload)
    monkeypatch.setattr("cogs.society.requests.submit_form", submit)
    return state


async def test_print_approve_needs_details_and_failure_stays_pending(soc, cog, arc_print):
    await configure(soc)
    await request_print(soc, cog)
    request = await only(database.print_requests)

    itx = FakeInteraction(soc.bot, soc.admin)  # no saved contact details
    await invoke(cog.print_action, itx, request_id=request.id, action="approve")
    assert "/exec set_details" in itx.text() and (await only(database.print_requests)).status == "PENDING_APPROVAL"

    arc_print.error = RubricAPIError("Arc said no")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.print_action, itx, request_id=request.id, action="approve")
    assert "Arc said no" in itx.text()
    updated = await only(database.print_requests)
    assert (updated.status, updated.decided_by) == ("PENDING_APPROVAL", None)


async def test_print_action_flow_and_allowance(soc, cog, arc_print):
    await configure(soc)
    await request_print(soc, cog)
    request = await only(database.print_requests)

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.print_action, itx, request_id=request.id, action="mark_ready")
    assert "not submitted anymore" in itx.text()

    for action, status in (("approve", "SUBMITTED"), ("mark_ready", "READY_FOR_PICKUP")):
        await invoke(cog.print_action, FakeInteraction(soc.bot, soc.exec), request_id=request.id, action=action)
        updated = await database.print_requests.get(soc.guild.id, request.id)
        assert updated is not None and updated.status == status
    assert (updated.decided_by, updated.arc_submission_uuid) == (soc.exec.id, "print-uuid")
    [(form_id, answers)] = arc_print.sent
    assert form_id == 5381 and answers["46828"] == "https://files/poster.pdf" and "46829" not in answers
    assert (answers["46819"], answers["46820"], answers["46824"]) == ("Ash Ketchum", "z1234567@ad.unsw.edu.au", "10")
    assert (answers["46825"], answers["46826"], answers["46827"]) == ("A4", "Single side", "Colour")
    assert "ready to grab" in (soc.member.dms[-1].embed.description or "")

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.print_allowance_, itx)
    assert "spent this year\n$10.00" in itx.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.print_action, itx, request_id=request.id, action="approve")
    assert "not pending approval anymore" in itx.text()


async def test_print_reject_and_list(soc, cog):
    await configure(soc)
    await request_print(soc, cog, file=FakeAttachment("member.pdf"))
    await request_print(soc, cog, user=soc.exec, file=FakeAttachment("exec.docx"))
    member_request = next(r for r in await database.print_requests.get_all() if r.file_name == "member.pdf")

    await invoke(cog.print_action, FakeInteraction(soc.bot, soc.exec), request_id=member_request.id, action="reject")
    assert (await database.print_requests.get(soc.guild.id, member_request.id)).status == "REJECTED"  # type: ignore[union-attr]
    assert "rejected" in (soc.member.dms[-1].embed.description or "")

    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_prints, mine)
    assert "No Results" in mine.text()  # their only request is closed
    mine = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.list_prints, mine, include_closed=True)
    assert "member.pdf" in mine.text() and "exec.docx" not in mine.text()
    everyone = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_prints, everyone, include_closed=True)
    assert "member.pdf" in everyone.text() and "exec.docx" in everyone.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.print_allowance_, itx)
    assert "spent this year\n$0.00" in itx.text()  # rejected/pending prints dont count


# --- delete ---

async def test_delete_rules(soc, cog):
    await submit_content(soc, cog)
    await book_room(soc, cog)
    content = await only(database.content_requests)
    booking = await only(database.room_bookings)

    other = FakeMember(soc.guild, "Other Di")
    itx = FakeInteraction(soc.bot, other)
    await invoke(cog.delete, itx, request_id=content.id)
    assert "can't delete it" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, request_id="nosuchid")
    assert "can't delete it" in itx.text()

    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, request_id=content.id)
    assert "request deleted" in itx.text()
    assert await database.content_requests.get_all() == []
    assert soc.member.dms == []

    # closed, submitter cant but an exec can
    await database.room_bookings.set_fields(soc.guild.id, booking.id, {"status": "APPROVED"})
    itx = FakeInteraction(soc.bot, soc.member)
    await invoke(cog.delete, itx, request_id=booking.id)
    assert "can't delete it" in itx.text()
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete, itx, request_id=booking.id)
    assert "request deleted" in itx.text()
    assert await database.room_bookings.get_all() == []
    assert "deleted by an exec" in (soc.member.dms[-1].embed.description or "")
    assert soc.member.dms[-1].embed.footer.text == f"from {soc.guild.name}"
    audit = await database.audit.recent(soc.guild.id)
    assert [a.entity_type for a in audit if a.action == "DELETE"] == ["room_booking", "content"]


async def test_location_autocomplete_offers_typed_past_and_campus(soc, cog, monkeypatch):
    await submit_content(soc, cog, location="The Quad Lawn")

    async def places():
        return ["Quadrangle", "Red Centre"]
    monkeypatch.setattr("utils.society.portal.campus_places", places)
    choices = await location_autocomplete(FakeInteraction(soc.bot, soc.member), "quad")
    assert [c.value for c in choices] == ["quad", "The Quad Lawn", "Quadrangle"]
