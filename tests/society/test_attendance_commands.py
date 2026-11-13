from unittest.mock import AsyncMock
import io
import itertools
from types import SimpleNamespace
from datetime import datetime, timedelta

import openpyxl
import pytest
from aiogoogle.excs import AuthError, HTTPError as GoogleHttpError
from PIL import Image

import utils.society.google as google
from cogs.society.attendance import Attendance, CheckInView
from database import database, RubricConfig, SocietyConfig, VerifiedUser
from cogs.society.event import Event
from database import Permission
from tests.society.harness import grant
from tests.society.harness import FakeInteraction, FakeMember, invoke
from utils.permissions import PermissionError
from utils.society.rubric import RubricAPIError, RubricSpecificEvent
from utils.society import society as society_utils
from utils.society.society import FormIDTransformer
from utils.society.portal import now

EVENT = "4242"
DEFAULT_ITEMS = [
    {"itemId": "i1", "title": "Full name", "questionItem": {"question": {"questionId": "1a2b", "required": True, "textQuestion": {}}}},
    {"itemId": "i2", "title": "Email", "questionItem": {"question": {"questionId": "3c4d", "required": True, "textQuestion": {}}}},
    {"itemId": "i3", "title": "Section break"},  # no question, ignored everywhere
]


class _Call:
    """Stands in for aiogoogle's dynamic resources: `drive.files.copy(**kw)` -> ("drive.files.copy", kw)."""
    def __init__(self, path: str):
        self.path = path

    def __getattr__(self, name):
        return _Call(f"{self.path}.{name}")

    def __call__(self, **kwargs):
        return self.path, kwargs


class FakeGoogle:
    """In-memory Drive + Forms behind google.__send, so the real request/parse code in utils.society.google runs."""
    def __init__(self):
        self.ids = (f"id{n}" for n in itertools.count(1))
        self.forms: dict[str, dict] = {}
        self.responses: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.posts: list[tuple[str, dict]] = []
        self.fail: dict[str, Exception] = {}  # request path to error to raise
        self.post_status = 200
        self.link_host = "docs.google.com"  # accounts.google.com = form needs sign in

    def add_form(self, title="Attendance", items=None) -> str:
        form_id = next(self.ids)
        self.forms[form_id] = {"formId": form_id, "info": {"title": title}, "items": list(items or DEFAULT_ITEMS),
                               "responderUri": f"https://docs.google.com/forms/d/e/pub-{form_id}/viewform"}
        return form_id

    def respond(self, form_id: str, answers: dict[str, str], when="2026-03-01T10:00:00Z"):
        self.responses.setdefault(form_id, []).append({
            "responseId": next(self.ids), "createTime": when,
            "answers": {qid: {"questionId": qid, "textAnswers": {"answers": [{"value": v}]}} for qid, v in answers.items()}})

    async def send(self, request: tuple[str, dict]) -> dict:
        path, kw = request
        self.calls.append(request)
        if path in self.fail:
            raise self.fail[path]
        match path:
            case "drive.files.list":
                return {"files": []}
            case "drive.files.create":
                return {"id": next(self.ids)}
            case "drive.about.get":
                return {"user": {"emailAddress": "societybot@example.com"}}
            case "drive.permissions.create" | "forms.forms.setPublishSettings":
                return {}
            case "drive.files.copy":
                if kw["fileId"] not in self.forms:
                    raise GoogleHttpError("404 File not found")
                new = self.add_form(kw["json"].get("name", "copy"), self.forms[kw["fileId"]]["items"])
                return {"id": new}
            case "drive.files.delete":
                if self.forms.pop(kw["fileId"], None) is None:
                    raise GoogleHttpError("404 File not found")
                return {}
            case "forms.forms.get":
                if kw["formId"] not in self.forms:
                    raise GoogleHttpError("404 Form not found")
                return self.forms[kw["formId"]]
            case "forms.forms.batchUpdate":
                form = self.forms[kw["formId"]]
                for req in kw["json"]["requests"]:
                    if "updateFormInfo" in req:
                        form["info"]["title"] = req["updateFormInfo"]["info"]["title"]
                    if "createItem" in req:
                        item = dict(req["createItem"]["item"])
                        item["questionItem"]["question"]["questionId"] = "7e57"
                        form["items"].insert(req["createItem"]["location"]["index"], item)
                return {}
            case "forms.forms.responses.list":
                # one response per page so pagination gets exercised
                rows = self.responses.get(kw["formId"], [])
                i = int(kw["pageToken"] or 0)
                page = {"responses": rows[i:i + 1]}
                if i + 1 < len(rows):
                    page["nextPageToken"] = str(i + 1)
                return page
        raise AssertionError(f"unexpected google call {path}")

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]


@pytest.fixture
def gapi(monkeypatch):
    fake = FakeGoogle()

    async def drive():
        return _Call("drive")

    async def forms():
        return _Call("forms")

    monkeypatch.setattr(google, "__drive", drive)
    monkeypatch.setattr(google, "__forms", forms)
    monkeypatch.setattr(google, "__send", fake.send)

    class Session:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def post(self, url, data):
            fake.posts.append((url, data))
            resp = SimpleNamespace(status=fake.post_status, url=SimpleNamespace(host="docs.google.com"))

            class Ctx:
                async def __aenter__(self):
                    return resp

                async def __aexit__(self, *_):
                    pass
            return Ctx()

        def get(self, url):
            resp = SimpleNamespace(status=200, url=SimpleNamespace(host=fake.link_host))

            class Ctx:
                async def __aenter__(self):
                    return resp

                async def __aexit__(self, *_):
                    pass
            return Ctx()

    monkeypatch.setattr(google.aiohttp, "ClientSession", Session)
    return fake


@pytest.fixture
def rubric_event(monkeypatch):
    calls = []

    async def fetch(session_id, society_id, event_id):
        calls.append(event_id)
        if event_id != int(EVENT):
            raise RubricAPIError("no such event")
        return RubricSpecificEvent(event_id=event_id, event_name="Games Night", event_description="", logo_url="",
                                   event_start_time=None, event_end_time=None, event_address="", society_id=1)  # type: ignore[arg-type]
    monkeypatch.setattr("cogs.society.event.fetch_specific_event", fetch)
    return calls


async def society_with_default_form(soc, gapi) -> str:
    default = gapi.add_form("Template")
    cog = Attendance(soc.bot)
    await invoke(cog.set_default_form, FakeInteraction(soc.bot, soc.exec), form_id=default)
    return (await database.society.get_by_id(soc.guild.id)).default_form_id  # type: ignore[union-attr]


async def prepared_event(soc, gapi) -> str:
    await database.rubrics.insert(RubricConfig(_id=soc.guild.id, session_id="sess", society_id="1"))
    await society_with_default_form(soc, gapi)
    await database.society.prepare_event(soc.guild.id, EVENT, None)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, itx, event_id=EVENT)
    return (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT]  # type: ignore[union-attr]


async def verify(soc, member: FakeMember, name: str, email: str):
    if await database.verify.get_by_id(soc.guild.id) is None:
        await database.verify.set_settings(soc.guild.id, 1, 2)
    await database.verify.insert_verified_user(soc.guild.id, VerifiedUser(user_id=member.id, name=name, email=email))


def xlsx_rows(file) -> list[tuple]:
    file.fp.seek(0)
    return list(openpyxl.load_workbook(io.BytesIO(file.fp.read())).active.iter_rows(values_only=True))


async def press(soc, message_id: int, user: FakeMember) -> FakeInteraction:
    itx = FakeInteraction(soc.bot, user, channel=soc.general)
    itx.message = soc.general.messages.get(message_id) or SimpleNamespace(id=message_id, edit=AsyncMock())  # type: ignore[assignment]
    await CheckInView().check_in.callback(itx)  # type: ignore[call-arg,arg-type]
    return itx


# --- shareable email / form editors ---

async def test_get_shareable_email(soc, gapi):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).get_shareable_email, itx)
    assert "societybot@example.com" in itx.text()


async def test_form_editors_add_list_remove(soc):
    cog = Attendance(soc.bot)
    bad = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.add_event_form_editor, bad, email="not an email")
    assert "Invalid email" in bad.text()

    await invoke(cog.add_event_form_editor, FakeInteraction(soc.bot, soc.exec), email="Treasurer@Example.com")
    assert (await database.society.get_by_id(soc.guild.id)).form_editors == ["treasurer@example.com"]  # type: ignore[union-attr]
    shown = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_event_form_editors, shown)
    assert "treasurer@example.com" in shown.text()

    await invoke(cog.remove_event_form_editor, FakeInteraction(soc.bot, soc.exec), email="TREASURER@example.com")
    assert (await database.society.get_by_id(soc.guild.id)).form_editors == []  # type: ignore[union-attr]


async def test_attendance_commands_need_permission(soc, gapi):
    cog = Attendance(soc.bot)
    for command in (Event(soc.bot).run_event, cog.set_default_form, Event(soc.bot).post_checkin):
        with pytest.raises(PermissionError):
            await invoke(command, FakeInteraction(soc.bot, soc.member), EVENT)


# --- default form / per event form ---

async def test_form_link_transformer():
    t = FormIDTransformer()
    assert await t.transform(None, "https://docs.google.com/forms/d/abc123/edit") == "abc123"  # type: ignore[arg-type]
    with pytest.raises(Exception, match="Link must be"):
        await t.transform(None, "https://example.com/abc")  # type: ignore[arg-type]


async def test_form_link_transformer_share_link():
    for link in ("https://docs.google.com/forms/d/abc123/edit?usp=sharing", "https://docs.google.com/forms/d/abc123/edit",
                 "https://docs.google.com/forms/d/e/abc123/viewform", "https://docs.google.com/forms/d/abc123"):
        assert await FormIDTransformer().transform(None, link) == "abc123"  # type: ignore[arg-type]


async def test_set_default_form_copies_and_replaces(soc, gapi):
    first = await society_with_default_form(soc, gapi)
    assert first in gapi.forms and "drive.files.copy" in gapi.paths()

    second_src = gapi.add_form("Template 2")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_default_form, itx, form_id=second_src)
    assert "Default form link has been set" in itx.text()
    second = (await database.society.get_by_id(soc.guild.id)).default_form_id  # type: ignore[union-attr]
    assert second not in (first, second_src) and second in gapi.forms
    assert first not in gapi.forms  # old copy removed from the bot's drive


async def test_set_default_form_bad_link_keeps_old_default(soc, gapi):
    first = await society_with_default_form(soc, gapi)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_default_form, itx, form_id="not-shared")
    assert "Invalid form link" in itx.text()
    # working default must survive a failed replacement
    assert (await database.society.get_by_id(soc.guild.id)).default_form_id == first  # type: ignore[union-attr]
    assert first in gapi.forms


async def test_set_default_form_declines_sign_in_form(soc, gapi):
    first = await society_with_default_form(soc, gapi)
    gapi.link_host = "accounts.google.com"
    copies = gapi.paths().count("drive.files.copy")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_default_form, itx, form_id=gapi.add_form("Private"))
    assert "Couldn't open the form from its link" in itx.text()
    assert gapi.paths().count("drive.files.copy") == copies
    assert (await database.society.get_by_id(soc.guild.id)).default_form_id == first  # type: ignore[union-attr]


async def test_set_form_needs_prepared_event(soc, gapi):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_form, itx, form_id=gapi.add_form(), event_id=EVENT)
    assert f"/event prepare {EVENT}" in itx.text()


async def test_set_form_copies_and_adds_zid_question(soc, gapi):
    await database.society.prepare_event(soc.guild.id, EVENT, None)
    src = gapi.add_form("Custom")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_form, itx, form_id=src, event_id=EVENT)
    assert "Form link has been set" in itx.text()
    form_id = (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT]  # type: ignore[union-attr]
    assert form_id != src and gapi.forms[form_id]["items"][0]["title"] == "zID"
    assert len(gapi.forms[src]["items"]) == len(DEFAULT_ITEMS)  # shared original untouched

    bad = FakeInteraction(soc.bot, soc.exec)
    await invoke(Attendance(soc.bot).set_form, bad, form_id="not-shared", event_id=EVENT)
    assert "Invalid form link" in bad.text()
    assert (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT] == form_id  # type: ignore[union-attr]
    assert form_id in gapi.forms


# --- run_event ---

async def test_run_event_errors(soc, gapi, rubric_event):
    Attendance(soc.bot)
    no_rubric = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, no_rubric, event_id=EVENT)
    assert "setup rubric first" in no_rubric.text()

    await database.rubrics.insert(RubricConfig(_id=soc.guild.id, session_id="sess", society_id="1"))
    not_prepared = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, not_prepared, event_id=EVENT)
    assert "prepare" in not_prepared.text()

    await database.society.prepare_event(soc.guild.id, "999", None)
    await database.society.prepare_event(soc.guild.id, "abc", None)
    for bad_id in ("999", "abc"):
        bad = FakeInteraction(soc.bot, soc.exec)
        await invoke(Event(soc.bot).run_event, bad, event_id=bad_id)
        assert "Invalid event id" in bad.text()

    await database.society.prepare_event(soc.guild.id, EVENT, None)
    no_default = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, no_default, event_id=EVENT)
    assert "form set_default" in no_default.text()


async def test_run_event_creates_form_and_qr(soc, gapi, rubric_event):
    form_id = await prepared_event(soc, gapi)
    form = gapi.forms[form_id]
    assert form["info"]["title"] == "Games Night Attendance Form"
    assert form["items"][0]["title"] == "zID"
    assert "forms.forms.setPublishSettings" in gapi.paths()

    # second run reuses the form, replace makes a new one and deletes the old
    cog = Attendance(soc.bot)
    again = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, again, event_id=EVENT)
    assert (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT] == form_id  # type: ignore[union-attr]
    assert form["responderUri"] in again.text()
    (qr,) = again.files()
    assert qr.filename == "qrcode.png"
    qr.fp.seek(0)
    assert Image.open(qr.fp).format == "PNG"

    await invoke(cog.add_event_form_editor, FakeInteraction(soc.bot, soc.exec), email="ed@example.com")
    replaced = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).run_event, replaced, event_id=EVENT, replace=True)
    new_id = (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT]  # type: ignore[union-attr]
    assert new_id != form_id and form_id not in gapi.forms
    assert ("drive.permissions.create", {"fileId": new_id, "json": {"type": "user", "role": "writer",
            "emailAddress": "ed@example.com"}, "sendNotificationEmail": "true", "fields": "id"}) in gapi.calls


async def test_run_event_google_down_keeps_old_form(soc, gapi, rubric_event):
    form_id = await prepared_event(soc, gapi)
    gapi.fail["drive.files.copy"] = GoogleHttpError("500 backend error")
    with pytest.raises(GoogleHttpError):
        await invoke(Event(soc.bot).run_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT, replace=True)
    assert (await database.society.get_by_id(soc.guild.id)).form_id_lookup[EVENT] == form_id  # type: ignore[union-attr]
    assert form_id in gapi.forms  # old form not deleted when the new one couldnt be made


async def test_google_auth_expired_surfaces_as_runtime_error(soc, monkeypatch):
    # real __send turns aiogoogle's AuthError into a "run token_generator" RuntimeError
    async def fail_as_user(_request):
        raise AuthError("invalid_grant")

    async def drive():
        return _Call("drive")
    monkeypatch.setattr(google.aiogoogle, "user_creds", {"access_token": "x"})
    monkeypatch.setattr(google.aiogoogle, "as_user", fail_as_user)
    monkeypatch.setattr(google, "__drive", drive)
    with pytest.raises(RuntimeError, match="token_generator"):
        await invoke(Attendance(soc.bot).get_shareable_email, FakeInteraction(soc.bot, soc.exec))


# --- spreadsheet ---

async def test_get_attendance_spreadsheet(soc, gapi, rubric_event):
    Attendance(soc.bot)
    missing = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, missing, event_id=EVENT)
    assert "run" in missing.text()

    form_id = await prepared_event(soc, gapi)
    gapi.respond(form_id, {"7e57": "z5111111", "1a2b": "Ash", "3c4d": "ash@example.com"})
    gapi.respond(form_id, {"7e57": "z5222222", "1a2b": "Bo", "3c4d": "bo@example.com"}, when="2026-03-01T10:05:00Z")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, itx, event_id=EVENT)
    (sheet,) = itx.files()
    assert sheet.filename == "Attendance Spreadsheet.xlsx"
    rows = xlsx_rows(sheet)
    assert rows[0] == ("timestamp", "zID", "Full name", "Email")
    # utc in, sydney (aedt, +11) out
    assert rows[1:] == [(datetime(2026, 3, 1, 21, 0), "z5111111", "Ash", "ash@example.com"),
                        (datetime(2026, 3, 1, 21, 5), "z5222222", "Bo", "bo@example.com")]


# --- AGM ---

def started_event(monkeypatch):
    # /event prepare reads the start time, shared rubric_event fixture has none
    async def fetch(session_id, society_id, event_id):
        return RubricSpecificEvent(event_id=event_id, event_name="AGM", event_description="", logo_url="",
                                   event_start_time=now() - timedelta(days=1), event_end_time=None,
                                   event_address="", society_id=1)
    monkeypatch.setattr("cogs.society.event.fetch_specific_event", fetch)


async def agm_events(soc) -> list[str]:
    return (await database.society.get_by_id(soc.guild.id)).agm_events  # type: ignore[union-attr]


async def test_prepare_marks_and_unmarks_the_agm(soc, gapi, monkeypatch):
    started_event(monkeypatch)
    await prepared_event(soc, gapi)
    await grant(soc.guild, soc.member_role, Permission.EVENT)

    denied = FakeInteraction(soc.bot, soc.member)
    await invoke(Event(soc.bot).prepare_event, denied, event_id=EVENT, agm=True)
    assert "EXEC permission" in denied.text() and await agm_events(soc) == []

    marked = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).prepare_event, marked, event_id=EVENT, agm=True)
    assert "It's the AGM" in marked.text() and await agm_events(soc) == [EVENT]

    # EVENT member cant unmark it by preparing again, or run it
    for command, kwargs in ((Event(soc.bot).prepare_event, {}), (Event(soc.bot).run_event, {})):
        itx = FakeInteraction(soc.bot, soc.member)
        await invoke(command, itx, event_id=EVENT, **kwargs)
        assert "EXEC permission" in itx.text()
    assert await agm_events(soc) == [EVENT]

    await invoke(Event(soc.bot).prepare_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT)
    assert await agm_events(soc) == []


async def test_agm_attendance_shows_verified(soc, gapi, rubric_event):
    form_id = await prepared_event(soc, gapi)
    await database.society.set_agm(soc.guild.id, EVENT, True)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    gapi.respond(form_id, {"7e57": "z5111111", "1a2b": "Cy Member", "3c4d": "z5111111@ad.unsw.edu.au"})
    gapi.respond(form_id, {"7e57": "z5999999", "1a2b": "Stranger", "3c4d": "s@example.com"})

    await grant(soc.guild, soc.member_role, Permission.EVENT)
    denied = FakeInteraction(soc.bot, soc.member)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, denied, event_id=EVENT)
    assert "EXEC permission" in denied.text() and denied.files() == []

    out = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, out, event_id=EVENT)
    assert "2 responses, 1 verified members" in out.text()
    rows = xlsx_rows(out.files()[0])
    assert rows[0][-1] == "Verified member"
    assert [(r[1], r[-1]) for r in rows[1:]] == [("z5111111", "Yes"), ("z5999999", "No")]


async def test_agm_attendance_name_question_mentions_zid(soc, gapi):
    items = [{"title": "Full name (as on zID)", "questionItem": {"question": {"questionId": "aa", "required": True}}},
             {"title": "zID", "questionItem": {"question": {"questionId": "bb", "required": True}}}]
    form_id = gapi.add_form("AGM", items)
    await database.society.prepare_event(soc.guild.id, EVENT, None)
    await database.society.set_form_id_for_event(soc.guild.id, EVENT, form_id)
    await database.society.set_agm(soc.guild.id, EVENT, True)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    gapi.respond(form_id, {"aa": "Cy Member", "bb": "z5111111"})
    out = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, out, event_id=EVENT)
    assert "1 verified members" in out.text()


# --- check-in message + reaction listener ---

async def test_post_checkin_errors(soc, gapi):
    Attendance(soc.bot)
    no_verify = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).post_checkin, no_verify, event_id=EVENT)
    assert "/verify setup" in no_verify.text()

    await database.verify.set_settings(soc.guild.id, 1, 2)
    no_form = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).post_checkin, no_form, event_id=EVENT)
    assert f"/event run {EVENT}" in no_form.text()


async def test_post_checkin_uses_the_id_when_rubric_is_down(soc, gapi, rubric_event, monkeypatch):
    await prepared_event(soc, gapi)
    await database.verify.set_settings(soc.guild.id, 1, 2)

    async def down(*_):
        raise RubricAPIError("down")
    monkeypatch.setattr("cogs.society.event.fetch_specific_event", down)
    itx = FakeInteraction(soc.bot, soc.exec, channel=soc.general)
    await invoke(Event(soc.bot).post_checkin, itx, event_id=EVENT)
    assert "Check-in message posted" in itx.text()
    assert soc.general.sent[-1].embed.title == f"Check in: Event {EVENT}"


async def checkin_message(soc, gapi, rubric_event) -> tuple[str, int]:
    form_id = await prepared_event(soc, gapi)
    await database.verify.set_settings(soc.guild.id, 1, 2)
    itx = FakeInteraction(soc.bot, soc.exec, channel=soc.general)
    await invoke(Event(soc.bot).post_checkin, itx, event_id=EVENT)
    assert "Check-in message posted" in itx.text()
    message = soc.general.sent[-1]
    assert message.embed.title == "Check in: Games Night"
    (msg_id,) = soc.general.messages
    assert isinstance(message.view, CheckInView)
    assert (await database.society.get_by_id(soc.guild.id)).attendance_messages == {str(msg_id): EVENT}  # type: ignore[union-attr]
    return form_id, msg_id


async def test_checkin_reaction_submits_form(soc, gapi, rubric_event):
    form_id, msg_id = await checkin_message(soc, gapi, rubric_event)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    itx = await press(soc, msg_id, soc.member)

    (url, data), = gapi.posts
    assert url == f"https://docs.google.com/forms/d/e/pub-{form_id}/formResponse"
    assert data == {f"entry.{0x7e57}": "z5111111", f"entry.{0x1a2b}": "Cy Member",
                    f"entry.{0x3c4d}": "z5111111@ad.unsw.edu.au"}
    assert itx.last.embed.description == "You're checked in." and itx.last.ephemeral  # type: ignore[union-attr]
    society = await database.society.get_by_id(soc.guild.id)
    assert society.reaction_attendance == {EVENT: {str(soc.member.id): True}}  # type: ignore[union-attr]

    # pressing again does nothing
    again = await press(soc, msg_id, soc.member)
    assert "already checked in" in again.text() and len(gapi.posts) == 1


async def test_replacing_form_keeps_checkins_that_reached_the_old_one(soc, gapi, rubric_event):
    _, msg_id = await checkin_message(soc, gapi, rubric_event)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    await press(soc, msg_id, soc.member)
    await invoke(Event(soc.bot).run_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT, replace=True)
    society = await database.society.get_by_id(soc.guild.id)
    assert society.reaction_attendance == {EVENT: {str(soc.member.id): False}}  # type: ignore[union-attr]
    records = await society_utils.attendance_records(soc.guild.id, society, EVENT)  # type: ignore[arg-type]
    assert [r["Email"] for r in records] == ["z5111111@ad.unsw.edu.au"]


async def test_checkin_unverified_and_closed(soc, gapi, rubric_event):
    _, msg_id = await checkin_message(soc, gapi, rubric_event)
    unknown = await press(soc, msg_id + 1, soc.member)
    assert "closed" in unknown.text() and gapi.posts == []

    # finishing the event closes the button and removes it from the post
    itx = await press(soc, msg_id, soc.member)
    assert "Verify first" in itx.text() and itx.last.ephemeral
    assert (await database.society.get_by_id(soc.guild.id)).reaction_attendance == {}  # type: ignore[union-attr]

    # finishing the event closes the button and removes it from the post
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    await invoke(Event(soc.bot).finish_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT)
    closed = await press(soc, msg_id, soc.member)
    assert "closed" in closed.text() and gapi.posts == []
    assert soc.general.messages[msg_id].log[-1].kind == "message_edit" and soc.general.messages[msg_id].log[-1].view is None


async def test_checkin_saved_when_google_fails_then_exported(soc, gapi, rubric_event):
    _, msg_id = await checkin_message(soc, gapi, rubric_event)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    await verify(soc, soc.exec, "Ash Exec", "ash@gmail.com")
    gapi.fail["forms.forms.get"] = GoogleHttpError("503 unavailable")
    assert "added to the form when attendance is exported" in (await press(soc, msg_id, soc.member)).text()

    # form rejects the submission (e.g. sign in required), saved for export too
    del gapi.fail["forms.forms.get"]
    gapi.post_status = 401
    assert "added to the form when attendance is exported" in (await press(soc, msg_id, soc.exec)).text()
    assert (await database.society.get_by_id(soc.guild.id)).reaction_attendance[EVENT] == {  # type: ignore[union-attr]
        str(soc.member.id): False, str(soc.exec.id): False}

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).get_attendance_spreadsheet, itx, event_id=EVENT)
    rows = xlsx_rows(itx.files()[0])
    assert rows[0] == ("timestamp", "zID", "Name", "Email")
    assert all(isinstance(r[0], datetime) for r in rows[1:])  # real dates, not text
    assert sorted((r[1:] for r in rows[1:]), key=lambda r: r[1]) == [(None, "Ash Exec", "ash@gmail.com"),
                                                                    ("z5111111", "Cy Member", "z5111111@ad.unsw.edu.au")]


async def test_pending_checkins_use_the_forms_columns(soc, monkeypatch):
    async def responses(_):
        # first response skipped the email, second is the same zid again, third has no zid
        return [{"timestamp": "2026-11-14T01:00:00.000000Z", "zID": "z5222222", "Full name (as on zID)": "Bo"},
                {"timestamp": "2026-11-14T01:01:00.000000Z", "zID": "Z5222222 ",
                 "Full name (as on zID)": "Bo", "Email (zID email)": "z5222222@ad.unsw.edu.au"},
                {"timestamp": "2026-11-14T01:01:30.000000Z", "zID": "", "Full name (as on zID)": "Guest"},
                {"timestamp": "2026-11-14T01:01:40.000000Z", "zID": "", "Full name (as on zID)": "Guest 2"}]
    monkeypatch.setattr(society_utils, "fetch_form_responses", responses)
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    config = SocietyConfig(_id=soc.guild.id, form_id_lookup={EVENT: "f"},
                           reaction_attendance={EVENT: {str(soc.member.id): False}},
                           checkin_times={EVENT: {str(soc.member.id): datetime(2026, 11, 14, 1, 2, 3)}})
    records = await society_utils.attendance_records(soc.guild.id, config, EVENT)
    assert [r["Full name (as on zID)"] for r in records] == ["Bo", "Guest", "Guest 2", "Cy Member"]
    assert records[3] == {"timestamp": "2026-11-14T01:02:03.000000Z", "zID": "z5111111",
                          "Full name (as on zID)": "Cy Member", "Email (zID email)": "z5111111@ad.unsw.edu.au"}


async def test_agm_checkin_closes_on_finish(soc, gapi, rubric_event):
    form_id = await prepared_event(soc, gapi)
    await database.society.set_agm(soc.guild.id, EVENT, True)
    await database.verify.set_settings(soc.guild.id, 1, 2)
    await invoke(Event(soc.bot).post_checkin, FakeInteraction(soc.bot, soc.exec, channel=soc.general), event_id=EVENT)
    (msg_id,) = soc.general.messages
    await verify(soc, soc.member, "Cy Member", "z5111111@ad.unsw.edu.au")
    assert "checked in" in (await press(soc, msg_id, soc.member)).text()
    assert gapi.posts[0][0].endswith(f"pub-{form_id}/formResponse")

    await invoke(Event(soc.bot).finish_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT)
    assert gapi.calls[-1] == ("forms.forms.setPublishSettings", {"formId": form_id, "json": {"publishSettings": {
        "publishState": {"isPublished": False, "isAcceptingResponses": False}}}})
    assert "closed" in (await press(soc, msg_id, soc.exec)).text()


async def test_finish_event_unpublishes_and_run_event_reopens(soc, gapi, rubric_event):
    Attendance(soc.bot)
    missing = FakeInteraction(soc.bot, soc.exec)
    await invoke(Event(soc.bot).finish_event, missing, event_id=EVENT)
    assert "run" in missing.text()

    form_id = await prepared_event(soc, gapi)
    await invoke(Event(soc.bot).finish_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT)
    state = {"publishSettings": {"publishState": {"isPublished": False, "isAcceptingResponses": False}}}
    assert gapi.calls[-1] == ("forms.forms.setPublishSettings", {"formId": form_id, "json": state})

    await invoke(Event(soc.bot).run_event, FakeInteraction(soc.bot, soc.exec), event_id=EVENT)
    assert ("forms.forms.setPublishSettings", {"formId": form_id, "json": {"publishSettings": {
            "publishState": {"isPublished": True, "isAcceptingResponses": True}}}}) in gapi.calls[-3:]
