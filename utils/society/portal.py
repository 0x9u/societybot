import asyncio
import logging
import re
import time

import aiohttp
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from discord import (AllowedMentions, Client, Color, Embed, ForumChannel, HTTPException, Interaction,
                     NotFound, Object, TextChannel, Thread, app_commands)
from discord.abc import Messageable

from database import (database, Permission, PortalConfig, ContentRequest, RoomBooking, PrintRequest, Claim, ExecDetails)
from utils.permissions import user_has_permission
from database.portal import AuditEntry, PolicyKind
from database.rubric import RubricConfig
from utils.embeds import error_embed, from_server
from utils.society.rubric import fetch_membership_count, RubricAPIError
from utils.embeds import dm_quietly
from config import config, ArcTier
from database import SocietyConfig
from database.society import sydney_today
from utils.society.grants import GrantSummary, summarise

TZ = ZoneInfo("Australia/Sydney")

def now() -> datetime:
    return datetime.now(TZ)

def local(dt: datetime) -> datetime:
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(TZ)

def fmt_dt(dt: datetime) -> str:
    return f"<t:{int(dt.timestamp())}:f>"

def parse_local(value: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    raise ValueError(f"`{value}` isn't `YYYY-MM-DD HH:MM`")

def parse_date(value: str) -> date:
    return parse_local(value).date()

def round2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


URGENCY_STAGES = ["plenty", "soon", "week", "imminent", "overdue"]

def urgency(deadline: datetime, at: datetime | None = None) -> tuple[int, str]:
    at = at or now()
    deadline = local(deadline)
    days = (deadline.date() - at.date()).days
    if deadline < at:
        overdue = -days
        return 4, f"{overdue}d overdue" if overdue > 0 else "Overdue"
    label = "Due today" if days == 0 else "Due tomorrow" if days == 1 else f"Due in {days}d"
    stage = 3 if days <= 2 else 2 if days <= 6 else 1 if days <= 14 else 0
    return stage, label


ARC_NOTICE_BUSINESS_DAYS = 7

def business_days_until(event: date, today: date) -> int:
    # mon-fri days from tomorrow through the event, inclusive
    days = 0
    d = today + timedelta(days=1)
    while d <= event:
        days += d.weekday() < 5
        d += timedelta(days=1)
    return days

def is_late_arc_submission(booking: RoomBooking, today: date | None = None) -> bool:
    today = today or now().date()
    if booking.status in ("SUBMITTED_TO_ARC", "APPROVED", "REJECTED", "COMPLETED") or booking.date < today:
        return False
    return business_days_until(booking.date, today) < ARC_NOTICE_BUSINESS_DAYS


# Arc's indoor spaces form; question/option ids read off the live form on 2026-11-08
ARC_ROOM_FORM_ID = 5912
ARC_FORM_LOCATIONS = {"CATS_ROOM": "No requirements", "LECTURE_THEATRE": "Lecture Theatre"}
ARC_EVENT_TYPES = ["Social - Activity", "Social - Meet-Up", "Workshop", "Internal Training (contributing members)",
                   "Presentation/Talk/Panel", "Dance/Performing Arts", "Mentoring",
                   "Internal Meeting (contributing members)", "Annual/extraordinary General Meeting",
                   "Networking/Industry Event", "Movie Night/show Screening", "Party/Cocktail Night"]
ARC_CAMPUSES = ["Upper Campus", "Middle Campus", "Lower Campus"]

def clean_zid(value: str) -> str | None:
    # "z1234567", or None if it isn't a zID
    zid = value.strip().lower()
    return "z" + zid.lstrip("z") if re.fullmatch(r"z?\d{7}", zid) else None

def valid_phone(value: str) -> bool:
    return re.fullmatch(r"\+?[\d\s()-]{6,20}", value.strip()) is not None

def parse_hhmm(value: str) -> tuple[int, int]:
    t = datetime.strptime(value.strip(), "%H:%M")
    return t.hour, t.minute

def _arc_datetime(d: date, hhmm: str) -> str:
    hour, minute = parse_hhmm(hhmm)
    return f"{d:%d/%m/%Y} {hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"

def _yes_no(value: object) -> str:
    return "Yes" if value else "No"

def arc_room_answers(b: RoomBooking, today: date | None = None) -> dict[str, str]:
    if not (b.contact_name and b.contact_zid and b.contact_phone and b.club_position):
        raise ValueError("This booking has no contact details for Arc's form (it was made before autofill).")
    if b.preferred_location not in ARC_FORM_LOCATIONS:
        raise ValueError(f"{status_label(b.preferred_location)} isn't on Arc's indoor spaces form, book it manually.")
    today = today or now().date()
    zid = b.contact_zid.lower().lstrip("z")
    known_type = b.event_type in ARC_EVENT_TYPES
    a = {
        "347304": b.contact_name, "347305": zid, "347306": b.contact_phone,
        "347307": f"z{zid}@ad.unsw.edu.au", "347310": b.club_position,
        "347311": _yes_no(b.other_clubs), "347320": b.event_name,
        "347321": b.event_type if known_type else "Other",
        "347324": "No - This is a single day event",
        "347325": _arc_datetime(b.date, b.start_time), "347326": _arc_datetime(b.date, b.end_time),
        "347328": str((b.date - today).days), "347329": f"{b.date:%A}",
        "347330": _yes_no(b.flexible_dates), "347333": b.repeating or "N/A",
        "347334": b.description, "347335": str(b.max_attendees),
        "347338": _yes_no(b.external_guests), "347341": _yes_no(b.loud_music),
        "347342": _yes_no(b.sponsorship), "347344": _yes_no(b.ticketing),
        "347346": "I understand", "347348": "NO PREFERENCE",
        "347377": b.room_requirements, "347378": "N/A",
        "347380": ARC_FORM_LOCATIONS[b.preferred_location], "347381": b.campus or "Other", "347385": "I agree",
        "347387": "Someone else" if b.safety_officer else "I am the Event Safety Officer",
    }
    optional = {"347312": b.other_clubs, "347322": None if known_type else b.event_type,
                "347331": b.flexible_dates, "347340": b.external_guests and str(b.external_guest_count or ""),
                "376596": b.external_guests, "347343": b.sponsorship, "347345": b.ticketing,
                "347388": b.safety_officer, "347389": b.safety_officer and (b.safety_officer_zid or "").lower().lstrip("z"),
                "369541": b.safety_officer and b.safety_officer_phone}
    return a | {k: v for k, v in optional.items() if v}


# question ids read off the live form on 2026-11-08
ARC_PRINT_FORM_ID = 5381
ARC_PRINT_SIDES = {"SINGLE": "Single side", "DOUBLE": "Double side, flip on long edge"}
ARC_PRINT_COLOURS = {"BW": "Black and White", "COLOUR": "Colour"}

def arc_print_answers(r: PrintRequest, club: str, contact: ExecDetails, file_url: str) -> dict[str, str]:
    pickup = local(r.pickup_at)
    a = {"46512": club, "46819": contact.full_name, "46820": contact.email, "46821": contact.phone,
         "46823": _arc_datetime(pickup.date(), pickup.strftime("%H:%M")), "46824": str(r.quantity),
         "46825": r.paper_size, "46826": ARC_PRINT_SIDES[r.sided], "46827": ARC_PRINT_COLOURS[r.colour],
         "46828": file_url}
    return a | ({"46829": r.details} if r.details else {})


# question/option ids and conditional logic read off the live form on 2026-11-08
ARC_EVENT_FORM_ID = 5169
ARC_EVENT_CAMPUS = {"On-Campus": "29904", "Off-Campus (NSW)": "29905", "Off-Campus (Interstate)": "29906",
                    "Off-Campus (International)": "29907"}

def arc_event_answers(affiliation: str, attendance: str, campus: str, overnight: bool, expenditure: Decimal,
                      income: Decimal) -> dict[str, str | list[dict[str, str]]]:
    a: dict[str, str | list[dict[str, str]]] = {"43643": affiliation, "44141": attendance, "44142": _yes_no(overnight)}
    # the form hides these otherwise, and a hidden question mustn't be answered
    if not attendance.startswith("Online"):
        a["43556"] = [{"optionId": ARC_EVENT_CAMPUS[campus], "value": campus}]
    if affiliation == "Arc Clubs":
        a |= {"43645": f"{expenditure:.2f}", "43646": f"{income:.2f}"}
    return a


FREEROOMS_SEARCH_URL = "https://freerooms.devsoc.app/api/rooms/search"
ROOM_USAGES = {"AUD": "Auditorium", "CMLB": "Computer Lab", "LAB": "Lab", "LCTR": "Lecture Hall",
               "MEET": "Meeting Room", "SDIO": "Studio", "TUSM": "Tutorial Room", "LIB": "Library Study Room"}

_campus_places: list[str] = []


async def campus_places() -> list[str]:
    # shortcut: kept until the bot restarts, rooms rarely change; add a ttl if new ones go missing
    if not _campus_places:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:  # autocomplete has 3s
            async with session.get("https://freerooms.devsoc.app/api/buildings") as resp:
                resp.raise_for_status()
                buildings = (await resp.json())["buildings"]
            async with session.get("https://freerooms.devsoc.app/api/rooms") as resp:
                resp.raise_for_status()
                rooms = (await resp.json())["rooms"]
        _campus_places.extend([b["name"] for b in buildings] + [a for b in buildings for a in b["aliases"]]
                              + [r["name"] for r in rooms.values()])
    return _campus_places


CONTENT_MANAGERS = (Permission.EVENT, Permission.MARKETING, Permission.EXEC)


async def own_only(interaction: Interaction, sees_all: tuple[Permission, ...]) -> int | None:
    # command checks don't run for autocomplete, so it scopes itself: the user's id, or None if they see everyone's
    if not sees_all or any([await user_has_permission(interaction, p) for p in sees_all]):
        return None
    return interaction.user.id


async def location_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    assert interaction.guild_id is not None
    requests = await database.content_requests.list(interaction.guild_id, None, await own_only(interaction, CONTENT_MANAGERS), limit=50)
    try:
        places = await campus_places()
    except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, AttributeError):  # the last three: freerooms changed shape
        places = []  # past locations still work, and it's retried on the next keypress
    wanted = current.strip().lower()
    # what they typed comes first, any address is allowed; a choice value can't be over 100 characters
    options = ([current] if wanted else []) + [r.location for r in requests] + places
    return [app_commands.Choice(name=p, value=p) for p in dict.fromkeys(options) if p and len(p) <= 100 and wanted in p.lower()][:25]


async def fetch_free_rooms(start: datetime, end: datetime, capacity: int | None = None,
                           usage: str | None = None, campus_side: str | None = None) -> dict[str, str]:
    params = {
        # freerooms wants ISO with milliseconds; utc avoids a '+' offset in the query string
        "datetime": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "duration": str(int((end - start).total_seconds() // 60)),
    }
    if capacity:
        params["capacity"] = str(capacity)
    if usage:
        params["usage"] = usage
    if campus_side:
        params["location"] = campus_side
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.get(FREEROOMS_SEARCH_URL, params=params) as resp:
            resp.raise_for_status()
            data = await resp.json()
    return {room_id: room["name"] for room_id, room in sorted(data.items()) if room.get("status") == "free"}


PRINT_RATES = {
    ("A4", "SINGLE", "BW"): Decimal("0.10"), ("A4", "SINGLE", "COLOUR"): Decimal("0.50"),
    ("A4", "DOUBLE", "BW"): Decimal("0.20"), ("A4", "DOUBLE", "COLOUR"): Decimal("0.90"),
    ("A3", "SINGLE", "BW"): Decimal("0.20"), ("A3", "SINGLE", "COLOUR"): Decimal("1.00"),
    ("A3", "DOUBLE", "BW"): Decimal("0.35"), ("A3", "DOUBLE", "COLOUR"): Decimal("1.75"),
}

def print_cost(paper_size: str, sided: str, colour: str, pages: int, quantity: int) -> Decimal:
    return round2(PRINT_RATES[(paper_size, sided, colour)] * pages * quantity)

def tier_for_members(count: int) -> ArcTier:
    # highest tier the count reaches, the lowest tier if it reaches none
    tiers = sorted(config.arc.tiers, key=lambda t: t.min_members)
    return next((t for t in reversed(tiers) if count >= t.min_members), tiers[0])

# guild id -> (fetched at, member count)
_member_count_cache: dict[int, tuple[float, int]] = {}
TIER_MAX_AGE_S = 24 * 60 * 60

async def arc_member_count(guild_id: int) -> int | None:
    # active members from rubric, cached a day; None when rubric isn't set up or never answered
    cached = _member_count_cache.get(guild_id)
    if cached is None or time.time() - cached[0] > TIER_MAX_AGE_S:
        rubric = await database.rubrics.get_by_id(guild_id)
        if rubric is None:
            return None
        try:
            count = int(await fetch_membership_count(rubric.session_id, rubric.society_id))
        except (RubricAPIError, ValueError, KeyError):
            logging.warning(f"Couldn't fetch Rubric member count for {guild_id}")
            return cached[1] if cached else None
        cached = (time.time(), count)
        _member_count_cache[guild_id] = cached
    return cached[1]

async def arc_tier(guild_id: int) -> tuple[ArcTier, int | None]:
    # printing still works without rubric, it just assumes the lowest tier
    count = await arc_member_count(guild_id)
    return tier_for_members(count or 0), count

async def grant_summary(guild_id: int, year: int | None = None) -> GrantSummary | str:
    # the year's arc grant budget, or why it can't be worked out
    count = await arc_member_count(guild_id)
    if count is None:
        return "Arc grant budgets need your member count from Rubric, run `/rubric setup` first."
    society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)
    year = year or society.fy_label(sydney_today())
    pending = await database.claims.list(guild_id, ["REIMBURSEMENT_PENDING"])
    return summarise(list(society.transactions.values()), pending, year, society.fy_label,
                     tier_for_members(count), count, config.arc)

SPENT_PRINT_STATUSES = ["PENDING_ARC_SUBMISSION", "SUBMITTED", "READY_FOR_PICKUP"]

async def print_allowance(guild_id: int) -> tuple[str, Decimal, Decimal]:
    tier, _ = await arc_tier(guild_id)
    # the allowance resets at midnight on 1 January in Sydney, not UTC
    year_start = datetime(local(now()).year, 1, 1, tzinfo=TZ)
    spent = sum((r.cost for r in await database.print_requests.list(guild_id, SPENT_PRINT_STATUSES)
                 if local(r.created_at) >= year_start), Decimal("0"))
    return tier.name, Decimal(tier.printing_allowance), round2(spent)


BASE_POLICIES: dict[str, list[str]] = {
    "TREASURY": [
        "No alcohol can be reimbursed.",
        "No personal transport (Uber, taxis, fuel) unless approved in writing beforehand.",
        "Claims made more than 3 weeks after the purchase may be refused.",
    ],
    "PRINTING": [
        "Requests with less than two full business days' notice may not be processed.",
        "Collect from the Arc Front Desk, 10AM–4PM on business days.",
        "Prints not collected within 1 week of the collection date are disposed of.",
        "Files must be print-ready PDF or Word. No trimming, cutting or stapling.",
    ],
    "ROOM_BOOKING": [
        f"Bookings must be submitted at least {ARC_NOTICE_BUSINESS_DAYS} business days before the event.",
    ],
    "CONTENT": [],
}

def policy_lines(config: PortalConfig, kind: PolicyKind) -> list[str]:
    return config.policies.get(kind, []) + BASE_POLICIES[kind]



PORTAL_COLOR = Color(0x00ffd1)

async def notify_user(client: Client, guild_id: int, user_id: int, title: str, body: str) -> None:
    try:
        user = client.get_user(user_id) or await client.fetch_user(user_id)
    except (HTTPException, NotFound):
        return  # user gone
    await dm_quietly(user, from_server(Embed(title=title[:256], description=body[:4096], color=PORTAL_COLOR),
                                       client.get_guild(guild_id)))

async def notify_execs(client: Client, guild_id: int, title: str, body: str, **send_kwargs) -> str | None:
    config = await database.portal.get_by_id(guild_id)
    if config is None or config.exec_channel_id is None:
        return None
    channel = client.get_channel(config.exec_channel_id)
    if not isinstance(channel, Messageable):
        return None
    embed = Embed(title=title[:256], description=body[:4096], color=PORTAL_COLOR, timestamp=now())
    try:
        message = await channel.send(embed=embed, **send_kwargs)
    except HTTPException:
        logging.warning(f"Couldn't post to exec channel in {guild_id}")
        return None
    return message.jump_url

NOT_NOTIFIED = "\n:warning: The exec channel couldn't be notified, tell an exec directly."
NO_THREAD = ("\n:warning: There's nowhere to post this request's thread, so the events team won't see it. "
             "An exec needs to set an events channel with `/exec set_channels`.")

async def audit(guild_id: int, user_id: int, action: str, entity_type: str, entity_id: str, details: str = "") -> None:
    await database.audit.insert(AuditEntry(guild_id=guild_id, user_id=user_id, action=action,  # type: ignore[arg-type]
                                           entity_type=entity_type, entity_id=entity_id, details=details[:500]))

async def require_rubric(interaction: Interaction) -> RubricConfig | None:
    assert interaction.guild is not None
    rubric = await database.rubrics.get_by_id(interaction.guild.id)
    if rubric is None:
        await interaction.followup.send(embed=error_embed("Please setup rubric first."))
    return rubric


def status_label(status: str) -> str:
    # only room bookings use this one, and it means arc said yes rather than the execs
    return "Arc approved" if status == "APPROVED" else status.replace("_", " ").lower()


def tick(b: bool) -> str:
    return ":white_check_mark:" if b else ":white_large_square:"

def content_embed(request: ContentRequest, submitter: str) -> Embed:
    done = request.status in ("CANCELLED", "COMPLETED")
    color = 0x71717a if request.status == "CANCELLED" else 0x16a34a if request.status == "COMPLETED" else 0x00ffd1
    embed = Embed(title=(f"[{request.status.title()}] " if done else "") + request.event_name,
                  description=request.key_points[:4096], color=color)
    when = fmt_dt(local(request.start)) + (f" – {fmt_dt(local(request.end))}" if request.end else "")
    embed.add_field(name="When", value=when, inline=False)
    embed.add_field(name="Where", value=request.location[:1024])
    embed.add_field(name="Content needed by",
                    value=f"{fmt_dt(local(request.deadline))} ({urgency(request.deadline)[1]})")
    embed.add_field(name="Requested", value=(
        f"{tick(request.banner_done)} Banner" if request.banner_required else "") +
        (f"\n{tick(bool(request.finished_blurb))} Blurb" if request.blurb_required else "") +
        (f"\n{tick(request.rubric_event_id is not None)} Rubric" if request.rubric_required else "") or "Nothing")
    embed.add_field(name="Status", value=status_label(request.status))
    embed.add_field(name="Submitted by", value=submitter)
    if request.portfolio:
        embed.add_field(name="Portfolio", value=request.portfolio)
    if request.other_notes:
        embed.add_field(name="Other notes", value=request.other_notes[:1024], inline=False)
    if request.rubric_event_id:
        embed.add_field(name="Rubric event", value=request.rubric_event_id)
    if request.finished_blurb:
        embed.add_field(name="Blurb", value=request.finished_blurb[:1024], inline=False)
    embed.set_footer(text=f"Request {request.id}")
    return embed

async def live_thread(client: Client, thread_id: int | None) -> Thread | None:
    # archived threads leave the cache and can't be edited; None means it's gone
    if not thread_id:
        return None
    try:
        channel = client.get_channel(thread_id) or await client.fetch_channel(thread_id)
    except NotFound:
        return None
    if not isinstance(channel, Thread):
        return None
    if channel.archived:
        await channel.edit(archived=False)
    return channel

async def sync_content_post(client: Client, request: ContentRequest, note: str | None = None) -> bool:
    """False when the request has no post or thread in the events channel."""
    config = await database.portal.get_by_id(request.guild_id)
    if config is None or config.events_channel_id is None:
        return False
    channel = client.get_channel(config.events_channel_id)
    embed = content_embed(request, f"<@{request.submitter_id}>")

    try:
        if request.message_id is not None and request.channel_id == config.events_channel_id:
            try:
                target = await live_thread(client, request.thread_id) if isinstance(channel, ForumChannel) else channel
                if isinstance(target, (TextChannel, Thread)):
                    await target.get_partial_message(request.message_id).edit(embed=embed)
                    if note and (thread := await live_thread(client, request.thread_id)):
                        await thread.send(note)
                    return True
            except NotFound:
                pass  # post deleted, post again

        ping = f"<@&{config.events_role_id}> " if config.events_role_id else ""
        content = f"{ping}New marketing request from <@{request.submitter_id}>: **{request.event_name}**."
        # the event name is member-written, only the role and person we meant may be pinged
        mentions = AllowedMentions(everyone=False, users=[Object(request.submitter_id)],
                                   roles=[Object(config.events_role_id)] if config.events_role_id else False)
        thread_name = request.event_name[:100]
        if isinstance(channel, ForumChannel):
            created = await channel.create_thread(name=thread_name, content=content, embed=embed, allowed_mentions=mentions)
            message_id, thread_id = created.message.id, created.thread.id
        elif isinstance(channel, TextChannel):
            message = await channel.send(content, embed=embed, allowed_mentions=mentions)
            thread = await message.create_thread(name=thread_name)
            message_id, thread_id = message.id, thread.id
        else:
            return False
        await database.content_requests.set_fields(request.guild_id, request.id, {
            "channel_id": channel.id, "message_id": message_id, "thread_id": thread_id})
        return True
    except HTTPException:
        logging.warning(f"Couldn't sync content request {request.id} to discord", exc_info=True)
        return False


def request_autocomplete(collection_name: str, label_field: str, sees_all: tuple[Permission, ...] = ()):
    async def autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        collection = getattr(database, collection_name)
        requests = await collection.list(interaction.guild_id, None, await own_only(interaction, sees_all), limit=100)
        return [app_commands.Choice(name=f"{getattr(r, label_field)} ({status_label(r.status)})"[:100], value=r.id)
                for r in requests
                if current.lower() in r.id or current.lower() in str(getattr(r, label_field)).lower()][:25]
    return autocomplete

content_autocomplete = request_autocomplete("content_requests", "event_name", CONTENT_MANAGERS)
room_autocomplete = request_autocomplete("room_bookings", "event_name", (Permission.EXEC,))
print_autocomplete = request_autocomplete("print_requests", "file_name", (Permission.EXEC,))
claim_autocomplete = request_autocomplete("claims", "supplier", (Permission.ACCOUNTING, Permission.EXEC))

__all__ = [
    "TZ", "now", "local", "fmt_dt", "parse_local", "parse_date", "round2",
    "URGENCY_STAGES", "urgency", "business_days_until", "is_late_arc_submission",
    "ARC_ROOM_FORM_ID", "ARC_PRINT_FORM_ID", "arc_print_answers", "ARC_FORM_LOCATIONS", "ARC_EVENT_TYPES", "ARC_CAMPUSES", "parse_hhmm", "arc_room_answers",
    "FREEROOMS_SEARCH_URL", "ROOM_USAGES", "fetch_free_rooms",
    "PRINT_RATES", "print_cost", "tier_for_members", "arc_member_count", "arc_tier", "print_allowance", "grant_summary",
    "require_rubric", "BASE_POLICIES", "policy_lines", "notify_user", "notify_execs", "audit", "status_label",
    "content_embed", "sync_content_post", "content_autocomplete", "room_autocomplete",
    "print_autocomplete", "claim_autocomplete", "PrintRequest", "Claim",
]
