"""Fills a LOCAL test database with mock society data for one guild, enough to try every society command.

    docker compose exec app uv run python -m scripts.seed_society 995186086185795584

Real channels, roles and members are looked up with the bot token so the mock data points at things that exist.
Everything this guild has in the local database is replaced. Refuses to run against anything but a local mongo.
"""
import asyncio
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlparse

import aiohttp

from database import (AhegsEntry, AhegsMeeting, AuditEntry, BankAccount, Claim, ContentRequest, ExecDetails, MiscConfig,
                      Permission, PortalConfig, PrintRequest, RoomBooking, RubricConfig, SocietyConfig, Transaction,
                      VerifiedUser, VerifyConfig, VerifyNonOTPConfig, database)
from database.society import GrantSubmission
from env import DISCORD_TOKEN, MONGO_URI
from utils.society.arc_ie import o_week
from utils.society.society import remember_event

LOCAL_HOSTS = {"localhost", "127.0.0.1", "mongo"}
EVENT, COMMITTED, AGM = "4242", "4243", "4244"  # mock Rubric event ids
TEXT_CHANNEL = 0


async def discord_get(session: aiohttp.ClientSession, path: str) -> list[dict]:
    async with session.get(f"https://discord.com/api/v10{path}", headers={"Authorization": f"Bot {DISCORD_TOKEN}"}) as r:
        r.raise_for_status()
        return await r.json()


async def guild_objects(guild_id: int) -> tuple[list[int], list[int], list[dict]]:
    """(text channel ids, assignable role ids, members) of the guild."""
    async with aiohttp.ClientSession() as session:
        channels = await discord_get(session, f"/guilds/{guild_id}/channels")
        roles = await discord_get(session, f"/guilds/{guild_id}/roles")
        members = await discord_get(session, f"/guilds/{guild_id}/members?limit=50")
    text = [int(c["id"]) for c in sorted(channels, key=lambda c: c["position"]) if c["type"] == TEXT_CHANNEL]
    assignable = [int(r["id"]) for r in sorted(roles, key=lambda r: r["position"])
                  if int(r["id"]) != guild_id and not r.get("managed")]
    humans = [m for m in members if not m["user"].get("bot")]
    return text, assignable, humans


def at(d: date, hour: int = 12) -> datetime:
    return datetime.combine(d, time(hour), tzinfo=timezone.utc)


def build_society(guild_id: int, year: int, people: list[str], role_ids: list[int]) -> SocietyConfig:
    society = SocietyConfig(_id=guild_id, financial_year=year, form_editors=["treasurer@example.com"])
    t1, t2, t3 = o_week(year, 1), o_week(year, 2), o_week(year, 3)

    def add(t: Transaction, *, ledger: bool = True, archive: int | None = None) -> Transaction:
        society.transactions[t.id] = t
        if archive is not None:
            society.archive_transactions.setdefault(str(archive), []).append(t.id)
            if t.portfolio:
                society.archive_portfolio_transactions.setdefault(str(archive), {}).setdefault(t.portfolio, []).append(t.id)
        elif ledger:
            society.ledger_transactions.append(t.id)
            if t.portfolio:
                society.portfolio_transactions.setdefault(t.portfolio, []).append(t.id)
        if t.event_id:
            society.event_transactions.setdefault(t.event_id, []).append(t.id)
        return t

    def tx(kind: str, day: date, amount: str, category: str, description: str, **kw) -> Transaction:
        return Transaction(type=kind, date=day, amount=Decimal(amount), category=category,  # type: ignore[arg-type]
                           description=description, **kw)

    # this year's ledger, spread over every term so the Arc export fills all three ledgers
    for portfolio in ("events", "marketing"):
        society.portfolio_transactions[portfolio] = []
    add(tx("DR", o_week(year - 1, 3) + timedelta(days=60), "3.00", "Food/Non-Alcoholic Drinks", "Exam snacks"))
    add(tx("DR", t1 - timedelta(days=24), "39.80", "Food/Non-Alcoholic Drinks", "O-Week stall snacks", portfolio="events",
           person=people[0], settled=True))
    add(tx("DR", t1 + timedelta(days=10), "24.99", "Equipment", "Card games", person=people[0]))
    add(tx("DR", t1 + timedelta(days=10), "49.90", "Equipment", "Speaker", portfolio="events", person=people[-1]))
    add(tx("DR", t1 + timedelta(days=18), "2.30", "Disposable Equipment", "Paper plates"))
    add(tx("DR", t1 + timedelta(days=25), "60.00", "Merchandise", "Sticker print run", portfolio="marketing"))
    add(tx("DR", t2 + timedelta(days=12), "22.96", "Food/Non-Alcoholic Drinks", "Picnic food", portfolio="events"))
    add(tx("DR", t2 + timedelta(days=30), "120.00", "Booking/Venue Hire", "Karaoke room", person=people[-1]))
    add(tx("DR", t3 + timedelta(days=5), "18.50", "Administrative Costs", "Domain renewal"))
    add(tx("DR", t3 + timedelta(days=9), "45.00", "Alcohol", "End of year drinks", alcohol_amount=Decimal("45.00")))
    add(tx("DR", t3 + timedelta(days=9), "25.00", "Other", "Software subscription", foreign_amount="USD 16.00"))
    add(tx("CR", t1 + timedelta(days=28), "150.00", "Arc Grants", "Activity grant: welcome night"))
    add(tx("CR", t1 + timedelta(days=40), "27.83", "Arc Grants", "Activity grant: picnic"))
    add(tx("CR", t2 + timedelta(days=4), "50.27", "Arc Grants", "Activity grant: karaoke"))
    add(tx("CR", t2 + timedelta(days=40), "80.00", "Sales", "Sticker sales", portfolio="marketing"))
    add(tx("CR", t3 + timedelta(days=2), "200.00", "Sponsorship", "Sponsor: local cafe"))
    add(tx("CR", t3 + timedelta(days=14), "35.00", "Membership fees", "Membership fees"))

    # last year's archive, for archive exports and culling
    for i, (kind, amount, category) in enumerate([("DR", "30.00", "Food/Non-Alcoholic Drinks"), ("DR", "75.00", "Equipment"),
                                                   ("CR", "120.00", "Arc Grants"), ("CR", "40.00", "Sales")]):
        add(tx(kind, o_week(year - 1, 1 + i % 3) + timedelta(days=20), amount, category, f"{year - 1} item {i + 1}",
               portfolio="events" if i % 2 else None), archive=year - 1)

    # a prepared event still running: uncommitted transactions, one with an Arc asset grant
    for event_id in (EVENT, COMMITTED, AGM):
        society.event_transactions[event_id] = []
        society.receipts_lookup[event_id] = []
    add(tx("DR", date.today() - timedelta(days=3), "64.20", "Food/Non-Alcoholic Drinks", "Games night pizza",
           event_id=EVENT, person=people[0]), ledger=False)
    speaker = add(tx("DR", date.today() - timedelta(days=3), "89.00", "Equipment", "Games night projector",
                     event_id=EVENT, person=people[-1]), ledger=False)
    add(tx("CR", date.today() - timedelta(days=2), "45.00", "Sales", "Games night tickets", event_id=EVENT), ledger=False)
    society.asset_grants[speaker.id] = GrantSubmission(status="submitted", submitted_at=at(date.today()), submitted_by=None)

    # a committed event with its activity grant waiting on Arc
    # committing keeps the event's transactions on the event and adds them to the ledger
    add(tx("DR", t2 + timedelta(days=30), "120.00", "Booking/Venue Hire", "Karaoke booking", event_id=COMMITTED))
    society.committed_events.append(COMMITTED)
    society.activity_grants[COMMITTED] = GrantSubmission(status="submitted", submitted_at=at(t2 + timedelta(days=32)))

    # the AGM, prepared and marked
    society.agm_events.append(AGM)

    society.budgets[str(year)] = {"Food/Non-Alcoholic Drinks": "300", "Equipment": "250", "Booking/Venue Hire": "200",
                                   "Merchandise": "100", "Alcohol": "50"}
    if role_ids:
        society.portfolio_roles["marketing"] = role_ids[0]
    return society


async def seed(guild_id: int):
    host = urlparse(MONGO_URI or "").hostname
    if host not in LOCAL_HOSTS:
        sys.exit(f"MONGO_URI points at {host}, refusing to overwrite a non-local database")

    channels, roles, members = await guild_objects(guild_id)
    if not channels or not members:
        sys.exit("The guild needs at least one text channel and one human member the bot can see")
    ids = [int(m["user"]["id"]) for m in members]
    names = [m.get("nick") or m["user"].get("global_name") or m["user"]["username"] for m in members]
    first, last = ids[0], ids[-1]
    channel, other_channel = channels[0], channels[min(1, len(channels) - 1)]
    year, today = date.today().year, date.today()

    for col in (database.society, database.verify, database.misc, database.portal, database.rubrics):
        await col.delete_by_id(guild_id)
    for requests in (database.content_requests, database.room_bookings, database.print_requests, database.claims):
        await requests._col.delete_many({"guild_id": guild_id})
    await database.audit._col.delete_many({"guild_id": guild_id})

    # everyone gets every permission so any account can try every command
    await database.misc.update_by_id(guild_id, MiscConfig(_id=guild_id, permissions={str(guild_id): list(Permission)}), upsert=True)

    await database.rubrics.update_by_id(guild_id, RubricConfig(_id=guild_id, session_id="mock-session", society_id="0",
                                                               channel_id=other_channel), upsert=True)

    verified = [VerifiedUser(user_id=uid, name=f"{name} Mock", email=f"z5{100000 + i:06d}@ad.unsw.edu.au")
                for i, (uid, name) in enumerate(zip(ids, names))]
    pending = [VerifyNonOTPConfig(user_id=999_000_000_000_000_001, name="Pending Person", email="pending@example.com")]
    await database.verify.update_by_id(guild_id, VerifyConfig(
        _id=guild_id, approval_channel_id=other_channel, verify_role_id=roles[0] if roles else guild_id,
        verified_users=verified, non_otp=pending), upsert=True)

    await database.society.update_by_id(guild_id, build_society(guild_id, year, [v.name for v in verified], roles), upsert=True)
    for name, event_id in (("AGM", AGM), ("Karaoke Night", COMMITTED), ("Games Night", EVENT)):  # event id autocomplete
        await remember_event(guild_id, name, event_id)

    ahegs = {str(uid): AhegsEntry(category="EXECUTIVE" if i == 0 else "SUBCOMMITTEE",
                                  position="President" if i == 0 else "Events Subcommittee",
                                  start=date(year, 1, 1), end=date(year, 12, 31)) for i, uid in enumerate(ids[:6])}
    meetings = [AhegsMeeting(title=f"Committee meeting {n}", date=today - timedelta(days=14 * n), hours=1.5,
                             attendee_ids=ids[:4]) for n in range(1, 4)]
    await database.portal.update_by_id(guild_id, PortalConfig(
        _id=guild_id, exec_channel_id=channel, events_channel_id=other_channel, events_role_id=roles[0] if roles else None,
        ahegs={str(year): ahegs}, ahegs_meetings={str(year): meetings}), upsert=True)

    await database.bank_accounts.update_by_id(first, BankAccount(
        _id=first, full_name=verified[0].name, account_name=verified[0].name, bsb="062-000", account_number="12345678",
        zid="z5100000", phone="0400000000"), upsert=True)
    await database.exec_details.update_by_id(first, ExecDetails(
        _id=first, full_name=verified[0].name, zid="z5100000", phone="0400000000", positions={str(guild_id): "President"}),
        upsert=True)

    soon = today + timedelta(days=10)
    for status in ("SUBMITTED", "IN_PROGRESS", "COMPLETED"):
        await database.content_requests.insert(ContentRequest(
            guild_id=guild_id, submitter_id=last, event_name=f"Games Night ({status.lower()})", start=at(soon, 18),
            end=at(soon, 21), location="Quad G040", key_points="Board games, pizza, everyone welcome",
            deadline=at(today + timedelta(days=4)), status=status, portfolio="marketing",  # type: ignore[arg-type]
            rubric_event_id=EVENT if status == "COMPLETED" else None,
            finished_blurb="Join us for board games and pizza!" if status == "COMPLETED" else None,
            banner_done=status == "COMPLETED"))
    for status in ("SUBMITTED", "SUBMITTED_TO_ARC"):
        await database.room_bookings.insert(RoomBooking(
            guild_id=guild_id, submitter_id=last, event_name="Games Night", event_type="Social", date=soon,
            start_time="18:00", end_time="21:00", description="Board games night", max_attendees=30,
            preferred_location="Quadrangle", room_requirements="Tables and a projector", status=status,  # type: ignore[arg-type]
            contact_name=verified[-1].name, contact_zid="z5100001", contact_phone="0400000001", club_position="Secretary",
            safety_officer=verified[0].name, safety_officer_zid="z5100000", safety_officer_phone="0400000000",
            submitted_to_arc_at=at(today) if status == "SUBMITTED_TO_ARC" else None))
    for status in ("PENDING_APPROVAL", "READY_FOR_PICKUP"):
        await database.print_requests.insert(PrintRequest(
            guild_id=guild_id, submitter_id=last, file_name="poster.pdf", pickup_at=at(soon, 10), quantity=20, pages=1,
            paper_size="A3", sided="SINGLE", colour="COLOUR", cost=Decimal("12.00"), status=status))  # type: ignore[arg-type]
    for status, amount in (("PENDING_APPROVAL", "18.40"), ("REIMBURSEMENT_PENDING", "32.10"), ("REIMBURSED", "9.95")):
        await database.claims.insert(Claim(
            guild_id=guild_id, submitter_id=last, amount=Decimal(amount), claimant_name=verified[-1].name,
            supplier="Woolworths", description=f"Snacks ({status.lower()})", expense_date=today - timedelta(days=5),
            category="Food/Non-Alcoholic Drinks", event_id=EVENT, receipt_id="mock-receipt", status=status))  # type: ignore[arg-type]

    for action, kind in (("CREATE", "claim"), ("APPROVE", "room_booking"), ("STATUS_CHANGE", "content_request")):
        await database.audit.insert(AuditEntry(guild_id=guild_id, user_id=first, action=action, entity_type=kind,  # type: ignore[arg-type]
                                               entity_id="mock", details="seeded"))

    print(f"Seeded guild {guild_id}: {len(ids)} members verified, events {EVENT} (running), {COMMITTED} (committed), "
          f"{AGM} (AGM), ledger for {year} and archive {year - 1}")


if __name__ == "__main__":
    asyncio.run(seed(int(sys.argv[1])))
