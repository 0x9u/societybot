import pytest
from datetime import date, datetime, timedelta
from decimal import Decimal

from database import Claim, RoomBooking, PrintRequest, SocietyConfig, Transaction, VerifiedUser, AhegsEntry
from utils.society.google import form_answer_fields
from utils.society.portal import (TZ, urgency, business_days_until, is_late_arc_submission, print_cost, tier_for_members,
                                  arc_room_answers)
from utils.society.rubric import form_responses, RubricAPIError
from utils.society.society import verified_answers
from cogs.society.transactions import budget_rows
from cogs.society.ahegs import ahegs_year, row_problems, export_rows


def test_urgency_stages():
    at = datetime(2026, 11, 9, 12, 0, tzinfo=TZ)
    assert urgency(at + timedelta(days=20), at) == (0, "Due in 20d")
    assert urgency(at + timedelta(days=10), at)[0] == 1
    assert urgency(at + timedelta(days=5), at)[0] == 2
    assert urgency(at + timedelta(hours=2), at) == (3, "Due today")
    assert urgency(at + timedelta(days=1), at) == (3, "Due tomorrow")
    assert urgency(at - timedelta(hours=1), at) == (4, "Overdue")
    assert urgency(at - timedelta(days=3), at) == (4, "3d overdue")


def test_business_days():
    monday = date(2026, 11, 9)
    assert business_days_until(monday + timedelta(days=7), monday) == 5  # next monday
    assert business_days_until(monday + timedelta(days=9), monday) == 7

    def booking(d: date, status="SUBMITTED"):
        return RoomBooking(guild_id=1, submitter_id=1, event_name="x", event_type="x", date=d, start_time="1",
                           end_time="2", description="x", max_attendees=1, preferred_location="OTHER",
                           safety_officer="x", room_requirements="x", status=status)
    assert is_late_arc_submission(booking(monday + timedelta(days=7)), monday)
    assert not is_late_arc_submission(booking(monday + timedelta(days=9)), monday)
    assert not is_late_arc_submission(booking(monday + timedelta(days=1), "APPROVED"), monday)
    assert not is_late_arc_submission(booking(monday - timedelta(days=1)), monday)


def test_arc_room_answers():
    b = RoomBooking(guild_id=1, submitter_id=1, event_name="Trivia", event_type="Quiz night", date=date(2026, 12, 11),
                    start_time="09:30", end_time="18:00", description="x", max_attendees=40,
                    preferred_location="LECTURE_THEATRE", room_requirements="Projector", contact_name="Ash",
                    contact_zid="Z1234567", contact_phone="0400000000", club_position="Pres",
                    safety_officer="Misty", safety_officer_zid="z7654321", safety_officer_phone="0411111111")
    a = arc_room_answers(b, date(2026, 11, 8))
    assert (a["347325"], a["347326"]) == ("11/12/2026 9:30 AM", "11/12/2026 6:00 PM")
    assert (a["347305"], a["347307"], a["347328"], a["347329"]) == ("1234567", "z1234567@ad.unsw.edu.au", "33", "Friday")
    # an event type Arc doesn't list goes in as Other plus the text
    assert (a["347321"], a["347322"]) == ("Other", "Quiz night")
    assert (a["347380"], a["347381"], a["347387"], a["347389"]) == ("Lecture Theatre", "Other", "Someone else", "7654321")
    # answers to questions Arc hides stay out
    assert "347312" not in a and "347340" not in a

    with pytest.raises(ValueError, match="book it manually"):
        arc_room_answers(b.model_copy(update={"preferred_location": "ROUNDHOUSE"}))
    with pytest.raises(ValueError, match="before autofill"):
        arc_room_answers(b.model_copy(update={"contact_name": None}))


def test_form_responses():
    questions = [{"questionId": "1", "questionType": "textfield", "options": [{"optionId": 10}]},
                 {"questionId": "2", "questionType": "multichoice",
                  "options": [{"optionId": 20, "description": "Yes"}, {"optionId": 21, "description": "No - single day"}]},
                 {"questionId": "3", "questionType": "section", "options": [{"optionId": 30}]}]
    out = form_responses(questions, {"1": "hi", "2": "No"})
    assert out[0]["responses"] == [{"optionId": 10, "value": "hi"}]
    assert out[1]["responses"] == [{"optionId": "21", "value": "No - single day"}]
    assert "responses" not in out[2] and "responses" not in questions[0]
    with pytest.raises(RubricAPIError, match="no option starting with 'Maybe'"):
        form_responses(questions, {"2": "Maybe"})


def test_printing():
    assert print_cost("A4", "SINGLE", "BW", 10, 3) == Decimal("3.00")
    assert print_cost("A3", "DOUBLE", "COLOUR", 3, 7) == Decimal("36.75")
    assert [tier_for_members(n).name for n in (0, 74, 75, 249, 250)] == ["Bronze", "Bronze", "Silver", "Silver", "Gold"]
    r = PrintRequest(guild_id=1, submitter_id=1, file_name="a.pdf", pickup_at=datetime.now(TZ), quantity=1,
                     pages=1, paper_size="A4", sided="SINGLE", colour="BW", cost="0.1")
    assert r.model_dump(by_alias=True)["cost"] == "0.10"


def test_form_answer_fields():
    form = {"items": [
        {"title": "zID", "questionItem": {"question": {"questionId": "1a2b", "required": True}}},
        {"title": "Full name (as on zID card)", "questionItem": {"question": {"questionId": "ff", "required": True}}},
        {"title": "Email", "questionItem": {"question": {"questionId": "10", "required": False}}},
        {"title": "Section header"},
    ]}
    answers = {"zid": "z1234567", "name": "Ash", "email": "z1234567@ad.unsw.edu.au"}
    assert form_answer_fields(form, answers) == {
        "entry.6699": "z1234567", "entry.255": "Ash", "entry.16": "z1234567@ad.unsw.edu.au"}
    form["items"].append({"title": "Dietary needs", "questionItem": {"question": {"questionId": "20", "required": True}}})
    assert form_answer_fields(form, answers) is None  # required question we can't answer


def test_verified_answers():
    unsw = VerifiedUser(user_id=1, name="Ash", email="Z1234567@ad.unsw.edu.au")
    other = VerifiedUser(user_id=2, name="Bo", email="bo@gmail.com")
    assert verified_answers(unsw)["zid"] == "z1234567"
    assert verified_answers(other)["zid"] == ""


def test_budget_rows():
    society = SocietyConfig(_id=1, financial_year=2026, budgets={"2026": {"Equipment": "100"}})
    spent = [Transaction(type="DR", amount="40", category="Equipment", date=date(2026, 3, 1), receipt_id="r"),
             Transaction(type="CR", amount="999", category="Equipment", date=date(2026, 3, 1))]
    claim = Claim(guild_id=1, submitter_id=1, amount="50", supplier="s", description="d",
                  expense_date=date(2026, 4, 1), category="Equipment", receipt_id="r")
    assert budget_rows(society, 2026, spent, [claim]) == [
        ("Equipment", Decimal("100"), Decimal("40.00"), Decimal("50.00"))]


def test_ahegs():
    assert ahegs_year(date(2026, 11, 30)) == 2026
    assert ahegs_year(date(2026, 12, 1)) == 2027
    entry = AhegsEntry(category="EXECUTIVE", position="President", start=date(2026, 1, 1), end=date(2026, 12, 31))
    assert row_problems("Ash", "1234567", "a@b.c", entry) == ["no valid zID (verify with a UNSW email)"]
    assert row_problems("Ash", "5234567", "a@b.c", entry) == []
    verified = {7: VerifiedUser(user_id=7, name="Ash", email="z5234567@ad.unsw.edu.au")}
    assert export_rows("EXECUTIVE", {"7": entry, "8": entry}, verified) == [
        ["Ash", 5234567, "z5234567@ad.unsw.edu.au", "President", date(2026, 1, 1), date(2026, 12, 31)]]


def test_membership_cache():
    import asyncio
    from datetime import timezone
    from types import SimpleNamespace
    import cogs.server.verify as verify
    from database import database
    from database.rubric import MembershipCache, RubricConfig

    store: dict = {}
    fetches = []

    class FakeCache:
        async def get_by_id(self, oid):
            return MembershipCache.model_validate(store[oid]) if oid in store else None
        async def update_by_id(self, oid, obj, upsert=False):
            store[oid] = obj.model_dump(by_alias=True)

    members = [SimpleNamespace(membership_id=11, full_name="Ash", email="z1@unsw.edu.au", phone_number="04")]
    async def fake_fetch(session_id, society_id):
        fetches.append(1)
        return members

    real_cache, real_fetch = getattr(database, "membership_cache", None), verify.fetch_memberships
    database.membership_cache, verify.fetch_memberships = FakeCache(), fake_fetch
    try:
        find = verify.Verify._Verify__find_membership
        rubric = RubricConfig(_id=1, session_id="s", society_id="1")
        by_id = lambda wanted: (lambda m: m.membership_id == wanted)
        assert asyncio.run(find(1, rubric, by_id("11"))).full_name == "Ash" and len(fetches) == 1
        assert asyncio.run(find(1, rubric, by_id("11"))) is not None and len(fetches) == 1  # served from cache
        members.append(SimpleNamespace(membership_id=12, full_name="Bo", email="b@x.com", phone_number=None))
        assert asyncio.run(find(1, rubric, by_id("12"))) is None and len(fetches) == 1  # miss right after a fetch
        store[1]["fetched_at"] = datetime.now(timezone.utc) - timedelta(minutes=5)
        assert asyncio.run(find(1, rubric, by_id("12"))).full_name == "Bo" and len(fetches) == 2  # miss refetches
        store[1]["fetched_at"] = datetime.now(timezone.utc) - timedelta(days=2)
        assert asyncio.run(find(1, rubric, by_id("11"))) is not None and len(fetches) == 3  # stale list refetched
    finally:
        database.membership_cache, verify.fetch_memberships = real_cache, real_fetch


def test_local_and_fmt_dt():
    from datetime import timezone
    from utils.society.portal import local, fmt_dt
    # naive datetimes from mongo are utc
    assert local(datetime(2026, 11, 8, 13, 30)) == datetime(2026, 11, 9, 0, 30, tzinfo=TZ)
    assert local(datetime(2026, 11, 8, 13, 30)).utcoffset() == timedelta(hours=11)  # AEDT
    # DST starts 2026-10-04 02:00 AEST (16:00 utc the day before)
    assert local(datetime(2026, 10, 3, 15, 30, tzinfo=timezone.utc)).hour == 1
    assert local(datetime(2026, 10, 3, 16, 30, tzinfo=timezone.utc)).hour == 3
    assert fmt_dt(datetime(2026, 1, 1, tzinfo=timezone.utc)) == "<t:1767225600:f>"
    assert fmt_dt(datetime(2026, 1, 1, 11, tzinfo=TZ)) == "<t:1767225600:f>"  # same instant in sydney


def test_parse_local():
    from utils.society.portal import parse_local, parse_date
    parsed = parse_local(" 2026-11-09 18:30 ")
    assert parsed == datetime(2026, 11, 9, 18, 30, tzinfo=TZ) and parsed.utcoffset() == timedelta(hours=11)
    assert parse_local("2026-07-01") == datetime(2026, 7, 1, tzinfo=TZ)
    assert parse_local("2026-07-01").utcoffset() == timedelta(hours=10)  # AEST in winter
    assert parse_date("2026-11-09 23:59") == date(2026, 11, 9)
    for bad in ("09/11/2026", "2026-13-01", "2026-11-09 25:00", ""):
        try:
            parse_local(bad)
            assert False, bad
        except ValueError:
            pass


def test_round2_half_up():
    from utils.society.portal import round2
    assert round2(Decimal("2.345")) == Decimal("2.35")
    assert round2(Decimal("2.344")) == Decimal("2.34")
    assert round2(Decimal("-2.345")) == Decimal("-2.35")
    assert str(round2(Decimal("3"))) == "3.00"


def test_arc_tier_and_print_allowance():
    import asyncio
    import time
    from datetime import timezone
    import utils.society.portal as portal
    from database import database

    portal._member_count_cache[42] = (time.time(), 250)  # fresh cache, no rubric call
    tier, count = asyncio.run(portal.arc_tier(42))
    assert tier == tier_for_members(250) and count == 250

    this_year = datetime(portal.now().year, 3, 1, tzinfo=timezone.utc)
    def req(cost, created_at):
        return PrintRequest(guild_id=42, submitter_id=1, file_name="a.pdf", pickup_at=created_at, quantity=1,
                            pages=1, paper_size="A4", sided="SINGLE", colour="BW", cost=cost, created_at=created_at)
    asked = []
    class FakePrints:
        async def list(self, guild_id, statuses):
            asked.append(statuses)
            # 12:30am on 1 January in Sydney is still 31 December in UTC, it counts for the new year
            new_year = datetime(this_year.year, 1, 1, 0, 30, tzinfo=TZ)
            return [req("1.10", this_year), req("2.20", this_year), req("4", new_year),
                    req("50", this_year.replace(year=this_year.year - 1))]
    real = getattr(database, "print_requests", None)
    database.print_requests = FakePrints()
    try:
        name, allowance, spent = asyncio.run(portal.print_allowance(42))
    finally:
        database.print_requests = real
        portal._member_count_cache.pop(42)
    assert name == tier.name and allowance == Decimal(tier.printing_allowance)
    assert spent == Decimal("7.30")  # last year's print ignored
    assert asked == [portal.SPENT_PRINT_STATUSES]


def test_policy_lines_and_labels():
    from database import PortalConfig
    from utils.society.portal import policy_lines, BASE_POLICIES, status_label, tick
    custom = PortalConfig(_id=1, policies={"TREASURY": ["Receipts within a week."]})
    assert policy_lines(custom, "TREASURY") == ["Receipts within a week."] + BASE_POLICIES["TREASURY"]
    assert policy_lines(custom, "CONTENT") == []
    assert status_label("REIMBURSEMENT_PENDING") == "reimbursement pending"
    assert (tick(True), tick(False)) == (":white_check_mark:", ":white_large_square:")


def test_short_id_and_sydney_today():
    from zoneinfo import ZoneInfo
    from database.portal import short_id
    from database.society import sydney_today
    ids = {short_id() for _ in range(100)}
    assert len(ids) == 100 and all(len(i) == 8 and int(i, 16) >= 0 for i in ids)
    assert sydney_today() == datetime.now(ZoneInfo("Australia/Sydney")).date()


def test_money_rounds_half_up():
    # stored amounts round the same way as round2, 2.345 is 2.35 not banker's 2.34
    t = Transaction(type="DR", amount="2.345", gst_amount="0.125", date=date(2026, 1, 1), receipt_id="r")
    assert (t.amount, t.gst_amount) == (Decimal("2.35"), Decimal("0.13"))
    claim = Claim(guild_id=1, submitter_id=1, amount="2.345", supplier="s", description="d",
                  expense_date=date(2026, 4, 1), category="Equipment", receipt_id="r")
    assert claim.amount == Decimal("2.35")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_activity_grant_answers_alcohol_and_overseas():
    from utils.society.grants import GrantEvidence, activity_grant_answers
    from cogs.society.event import non_alcohol_gst
    e = GrantEvidence(event_id=1, event_name="Gala", event_start=datetime(2026, 11, 1, 18), description="x",
                      event_end=datetime(2026, 11, 1, 22), category="Social Event", contact_name="Ash",
                      contact_email="a@b.c", arc_members=1, attendees=1, attendance_fees="Free",
                      attendance_url="a.xlsx", photo_url="p.jpg", expenditure=Decimal("300"),
                      expenditure_gst=Decimal("20"), income=Decimal("0"), breakdown_url="b.xlsx",
                      marketing_url="p.jpg", receipts=[], alcohol=Decimal("80"),
                      overseas=[("Decorations", "USD 50.00", Decimal("77.10"), "r.pdf"),
                                ("Stickers", "EUR 5.00", Decimal("8.20"), None)])
    a = activity_grant_answers(e)
    assert (a["44645"], a["44647"], a["44648"], a["44649"], a["44650"]) == ("$200+", "220.00", "20.00", "80.00", "Yes")
    assert a["44652"] == ("Decorations: USD 50.00 was charged as $77.10 AUD\n"
                          "Stickers: EUR 5.00 was charged as $8.20 AUD")
    # only purchases with a receipt go in the upload table
    assert a["44651"] == [{"optionId": "31825", "value": "Decorations", "rowId": 0},
                          {"optionId": "31826", "value": "r.pdf", "rowId": 0}]

    plain = activity_grant_answers(GrantEvidence(**(e.__dict__ | {"alcohol": Decimal("0"), "overseas": []})))
    assert plain["44650"] == "No" and "44649" not in plain and "44651" not in plain and "44652" not in plain

    # $22 with $2 GST, half of it alcohol: only the non-alcohol half's GST counts
    assert non_alcohol_gst(Transaction(type="DR", amount="22", gst_amount="2", alcohol_amount="11")) == Decimal("1.00")
    assert non_alcohol_gst(Transaction(type="DR", amount="0", gst_amount="0")) == 0
