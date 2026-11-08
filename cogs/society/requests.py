import logging
from typing import Literal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from discord import (app_commands, Attachment, Embed, Interaction, Role, Thread, TextChannel,
                     HTTPException)
from utils.categories import SOCIETY
from discord.ext import commands

from database import database, Permission, ContentRequest, RoomBooking, PrintRequest
from database.portal import PolicyKind
from utils.embeds import error_embed, success_embed
from utils.permissions import has_permission, user_has_permission
from utils.society.rubric import fetch_specific_event, submit_form, RubricAPIError
from utils.society.society import PortfolioInput, PortfolioOptionalInput, recent_event_ids
from utils.society.portal import (
    now, local, fmt_dt, parse_local, parse_date, urgency, URGENCY_STAGES, is_late_arc_submission,
    print_cost, print_allowance, policy_lines, notify_user, notify_execs, audit, status_label,
    sync_content_post, content_embed, content_autocomplete, room_autocomplete, print_autocomplete,
    PORTAL_COLOR, ROOM_USAGES, fetch_free_rooms,
    ARC_ROOM_FORM_ID, ARC_FORM_LOCATIONS, ARC_EVENT_TYPES, ARC_CAMPUSES, parse_hhmm, arc_room_answers,
)
import asyncio
import aiohttp
from views import PaginationView, PageGenerator, Page
from views.portal import ConfirmView

CONTENT_STATUSES = ["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "AWAITING_INFORMATION", "COMPLETED", "CANCELLED"]
ROOM_STATUSES = ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION", "SUBMITTED_TO_ARC",
                 "APPROVED", "REJECTED", "COMPLETED"]
ROOM_LOCATIONS = ["LECTURE_THEATRE", "CATS_ROOM", "SECLAB", "ROUNDHOUSE", "OUTDOOR_SPACE", "OTHER"]
PRINT_ACTIONS = {
    "approve": ("PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "approved and will be sent to Arc"),
    "reject": ("PENDING_APPROVAL", "REJECTED", "rejected"),
    "mark_submitted": ("PENDING_ARC_SUBMISSION", "SUBMITTED", "submitted to Arc"),
    "mark_ready": ("SUBMITTED", "READY_FOR_PICKUP", "ready to collect from the Arc Front Desk"),
}
OPEN_CONTENT = ["SUBMITTED", "AWAITING_INFORMATION", "IN_PROGRESS"]
REMINDER_INTERVAL_MINUTES = 10

def choices(values: list[str]) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=status_label(v), value=v) for v in values]


async def event_type_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=t, value=t) for t in ARC_EVENT_TYPES if current.lower() in t.lower()][:25]


async def confirm_policy(interaction: Interaction, kind: PolicyKind, summary: Embed) -> bool:
    assert interaction.guild is not None
    lines = policy_lines(await database.portal.get_or_default(interaction.guild.id), kind)
    if not lines:
        return True
    summary.add_field(name="Policies", value="\n".join(f"• {line}" for line in lines)[:1024], inline=False)
    view = ConfirmView(interaction.user.id)
    await interaction.followup.send(embed=summary, view=view, ephemeral=True)
    await view.wait()
    if not view.confirmed:
        await interaction.followup.send(embed=error_embed("Cancelled, nothing was submitted."), ephemeral=True)
    return view.confirmed


class Requests(commands.GroupCog, name="requests", description="Content, room booking and printing requests", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    async def cog_load(self):
        self.scheduler.add_job(self.send_reminders, "interval", minutes=REMINDER_INTERVAL_MINUTES,
                               id="content_reminders", replace_existing=True)
        self.scheduler.start()

    async def cog_unload(self):
        self.scheduler.shutdown(wait=False)

    @app_commands.command(name="set_portfolio_role",
                          description="Set the role pinged for a portfolio's content deadlines (empty to clear).",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_portfolio_role(self, interaction: Interaction, portfolio: PortfolioInput, role: Role | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        society = await database.society.get_by_id(interaction.guild.id)
        if society is None or portfolio not in society.portfolio_transactions:
            await interaction.followup.send(embed=error_embed(f"Run `/transactions create_portfolio {portfolio}` first."))
            return
        await database.society.set_portfolio_role(interaction.guild.id, portfolio, role.id if role else None)
        await interaction.followup.send(embed=success_embed(
            f"{portfolio} deadlines now ping {role.mention}." if role else f"Cleared the role for {portfolio}."))

    @app_commands.command(name="content", description="Request graphics/blurb/Rubric event for an event.")
    @app_commands.describe(start="Event start, YYYY-MM-DD HH:MM", end="Event end, YYYY-MM-DD HH:MM",
                           deadline="When the content is needed by, YYYY-MM-DD HH:MM",
                           key_points="What the post should say",
                           portfolio="Portfolio running the event (its role gets deadline reminders)")
    @app_commands.guild_only()
    async def content(self, interaction: Interaction,
                      event_name: app_commands.Range[str, 1, 200], start: str,
                      location: app_commands.Range[str, 1, 200], key_points: app_commands.Range[str, 1, 2000],
                      deadline: str, end: str | None = None,
                      banner: bool = True, blurb: bool = True, rubric_event: bool = False,
                      portfolio: PortfolioOptionalInput = None, notes: app_commands.Range[str, 1, 1000] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            start_dt, deadline_dt = parse_local(start), parse_local(deadline)
            end_dt = parse_local(end) if end else None
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if end_dt is not None and end_dt < start_dt:
            await interaction.followup.send(embed=error_embed("The event ends before it starts."))
            return
        if portfolio is not None:
            society = await database.society.get_by_id(interaction.guild.id)
            if society is None or portfolio not in society.portfolio_transactions:
                await interaction.followup.send(embed=error_embed(f"Portfolio {portfolio} doesn't exist."))
                return

        request = ContentRequest(guild_id=interaction.guild.id, submitter_id=interaction.user.id,
                                 event_name=event_name, start=start_dt, end=end_dt, location=location,
                                 key_points=key_points, deadline=deadline_dt, banner_required=banner,
                                 blurb_required=blurb, rubric_required=rubric_event, other_notes=notes,
                                 portfolio=portfolio)
        if not await confirm_policy(interaction, "CONTENT", content_embed(request, interaction.user.mention)):
            return

        await database.content_requests.insert(request)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "content_request", request.id, event_name)
        await notify_execs(self.bot, interaction.guild.id, f"New Content Request: {event_name}",
                           f"From {interaction.user.mention}. Due {fmt_dt(deadline_dt)}. `{request.id}`")
        if rubric_event:
            await notify_execs(self.bot, interaction.guild.id, f"Rubric Event Required: {event_name}",
                               f"Attach it with `/requests content_link_rubric {request.id} <event id>`.")
        await sync_content_post(self.bot, request)
        await interaction.followup.send(embed=success_embed(f"Content request `{request.id}` submitted."))

    @app_commands.command(name="content_list", description="List content requests (yours, unless you manage events).")
    @app_commands.guild_only()
    async def content_list(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        manager = await user_has_permission(interaction, Permission.EVENT)
        requests = await database.content_requests.list(
            interaction.guild.id, None if include_closed else OPEN_CONTENT + ["ASSIGNED"],
            None if manager else interaction.user.id)
        requests.sort(key=lambda r: r.deadline)

        async def pages() -> PageGenerator:
            for r in requests:
                yield Page(name=f"{r.event_name} ({status_label(r.status)}) `{r.id}`",
                           value=f"Due {fmt_dt(local(r.deadline))}, {urgency(r.deadline)[1]}"
                                 f"\nEvent {fmt_dt(local(r.start))} at {r.location}"
                                 f"\nBy <@{r.submitter_id}>" + (f", portfolio {r.portfolio}" if r.portfolio else ""))
        view = await PaginationView.create(interaction, pages(), title="Content requests",
                                           description="Soonest deadline first.", ephemeral=True)
        await view.wait()

    @app_commands.command(name="content_status", description="Change a content request's status.",
                          extras={"permission": Permission.EVENT})
    @app_commands.choices(status=choices(CONTENT_STATUSES))
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def content_status(self, interaction: Interaction, request_id: str, status: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        old = await database.content_requests.get(interaction.guild.id, request_id)
        request = await database.content_requests.set_fields(interaction.guild.id, request_id, {"status": status})
        if old is None or request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return
        if old.status != status:
            await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", "content_request",
                        request_id, f"{old.status} -> {status}")
            if request.submitter_id != interaction.user.id:
                await notify_user(self.bot, request.submitter_id, f"Content request: {request.event_name}",
                                  f"Status changed to {status_label(status)}.")
        await sync_content_post(self.bot, request,
                                f"Status changed to **{status_label(status)}** by {interaction.user.mention}.")
        await interaction.followup.send(embed=success_embed(f"Status set to {status_label(status)}."))

    @app_commands.command(name="content_deliver", description="Upload the finished banner and/or blurb.",
                          extras={"permission": Permission.MARKETING})
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.MARKETING)
    async def content_deliver(self, interaction: Interaction, request_id: str,
                              banner: Attachment | None = None,
                              blurb: app_commands.Range[str, 1, 4000] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        if banner is None and blurb is None:
            await interaction.followup.send(embed=error_embed("Give a banner, a blurb, or both."))
            return
        fields: dict = {}
        if banner is not None:
            fields["banner_done"] = True
        if blurb is not None:
            fields["finished_blurb"] = blurb.strip() or None
        request = await database.content_requests.set_fields(interaction.guild.id, request_id, fields)
        if request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return

        thread = self.bot.get_channel(request.thread_id or 0)
        if isinstance(thread, Thread) and banner is not None:
            # posting the file keeps it on discord, so nothing else needs storing
            await thread.send(f"Banner from {interaction.user.mention}", file=await banner.to_file())
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "content_request", request_id, "deliverables")
        await notify_user(self.bot, request.submitter_id, f"Content ready: {request.event_name}",
                          "Marketing uploaded " + " and ".join(k for k, v in (("the banner", banner), ("the blurb", blurb)) if v) + ".")
        await sync_content_post(self.bot, request, f"{interaction.user.mention} updated the content.")
        await interaction.followup.send(embed=success_embed("Content delivered."))

    @app_commands.command(name="content_link_rubric", description="Attach the Rubric event to a content request.",
                          extras={"permission": Permission.EXEC})
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def content_link_rubric(self, interaction: Interaction, request_id: str, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if rubric is None:
            await interaction.followup.send(embed=error_embed("Please setup rubric first."))
            return
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id."))
            return

        request = await database.content_requests.set_fields(
            interaction.guild.id, request_id, {"rubric_event_id": event_id, "status": "IN_PROGRESS"})
        if request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return
        history = recent_event_ids[interaction.guild.id]
        if (event.event_name, event_id) not in history:
            history.appendleft((event.event_name, event_id))
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "content_request", request_id, f"rubric {event_id}")
        await notify_user(self.bot, request.submitter_id, f"Rubric event attached: {request.event_name}",
                          f"Rubric event {event_id} ({event.event_name}) was attached.")
        await sync_content_post(self.bot, request, f"{interaction.user.mention} attached the Rubric event.")
        await interaction.followup.send(embed=success_embed(
            f"Linked Rubric event {event.event_name}. Run `/society prepare_event {event_id}` to start its accounting."))

    @app_commands.command(name="content_grant", description="Mark whether the Arc activity grant was submitted.",
                          extras={"permission": Permission.EVENT})
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def content_grant(self, interaction: Interaction, request_id: str, submitted: bool = True):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        request = await database.content_requests.set_fields(
            interaction.guild.id, request_id, {"activity_grant_submitted": submitted})
        if request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "content_request", request_id,
                    f"activity grant {'submitted' if submitted else 'not submitted'}")
        await interaction.followup.send(embed=success_embed("Activity grant updated."))

    async def send_reminders(self):
        for config in await database.portal.get_all():
            if not config.reminders or config.events_channel_id is None:
                continue
            society = await database.society.get_by_id(config.id)
            for request in await database.content_requests.list(config.id, OPEN_CONTENT):
                if request.thread_id is None:
                    continue
                stage, label = urgency(request.deadline)
                if stage <= request.reminder_stage:
                    continue
                # claim the stage first so a failed send doesn't double ping
                await database.content_requests.set_fields(config.id, request.id, {"reminder_stage": stage})
                if request.reminder_stage == -1:
                    continue  # first stage seen is recorded silently
                role_id = (society.portfolio_roles.get(request.portfolio) if society and request.portfolio else None) \
                    or config.events_role_id
                ping = f"<@&{role_id}> " if role_id else ""
                due = fmt_dt(local(request.deadline))
                text = (f"{ping}⏰ Content for **{request.event_name}**: "
                        + (f"overdue (it was due {due})." if URGENCY_STAGES[stage] == "overdue"
                           else f"{label.lower()} ({due})."))
                channel = self.bot.get_channel(request.thread_id) or self.bot.get_channel(config.events_channel_id)
                if isinstance(channel, (Thread, TextChannel)):
                    try:
                        await channel.send(text)
                    except HTTPException:
                        logging.warning(f"Couldn't send reminder for content request {request.id}")

    @app_commands.command(name="room_booking", description="Request a room, an exec approves it and the bot fills in Arc's form.")
    @app_commands.describe(event_type="Pick one of Arc's types, or type your own", date="YYYY-MM-DD",
                           start_time="24h, e.g. 18:00", end_time="24h, e.g. 21:00",
                           room_requirements="What you need from the room (projector, whiteboard, specific rooms...)",
                           full_name="Your name as on your student ID", zid="Your zID", phone="Your phone number",
                           position="Your position in the club",
                           external_guests="Who any non-UNSW guests are and why they're coming",
                           external_guest_count="How many non-UNSW guests",
                           safety_officer_name="Event safety officer, leave empty if it's you",
                           safety_officer_zid="Safety officer's zID", safety_officer_phone="Safety officer's phone",
                           loud_music="Will there be music or high noise levels?",
                           sponsorship="Sponsorship details, if the club is sponsored for this",
                           ticketing="Ticket/cost details, if attendees pay anything",
                           other_clubs="Other clubs running this with you",
                           flexible_dates="Other dates and times that would work",
                           repeating="Details if this repeats (each date still needs its own booking)",
                           campus="Preferred part of campus")
    @app_commands.autocomplete(event_type=event_type_autocomplete)
    @app_commands.choices(location=choices(ROOM_LOCATIONS),
                          campus=[app_commands.Choice(name=c, value=c) for c in ARC_CAMPUSES])
    @app_commands.guild_only()
    async def room_booking(self, interaction: Interaction,
                           event_name: app_commands.Range[str, 1, 200], event_type: app_commands.Range[str, 1, 100],
                           date: str, start_time: app_commands.Range[str, 1, 20], end_time: app_commands.Range[str, 1, 20],
                           description: app_commands.Range[str, 1, 2000], max_attendees: app_commands.Range[int, 1],
                           location: str, room_requirements: app_commands.Range[str, 1, 1000],
                           full_name: app_commands.Range[str, 1, 100], zid: app_commands.Range[str, 7, 8],
                           phone: app_commands.Range[str, 6, 20], position: app_commands.Range[str, 1, 100],
                           external_guests: app_commands.Range[str, 1, 500] | None = None,
                           external_guest_count: app_commands.Range[int, 1] | None = None,
                           safety_officer_name: app_commands.Range[str, 1, 100] | None = None,
                           safety_officer_zid: app_commands.Range[str, 7, 8] | None = None,
                           safety_officer_phone: app_commands.Range[str, 6, 20] | None = None,
                           loud_music: bool = False,
                           sponsorship: app_commands.Range[str, 1, 500] | None = None,
                           ticketing: app_commands.Range[str, 1, 500] | None = None,
                           other_clubs: app_commands.Range[str, 1, 300] | None = None,
                           flexible_dates: app_commands.Range[str, 1, 300] | None = None,
                           repeating: app_commands.Range[str, 1, 500] | None = None,
                           campus: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            event_date = parse_date(date)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        try:
            backwards = parse_hhmm(end_time) <= parse_hhmm(start_time)
        except ValueError:
            await interaction.followup.send(embed=error_embed("Times must be 24h HH:MM, e.g. 18:00."))
            return
        problem = ("The end time must be after the start time." if backwards
                   else "Add `external_guest_count` too, Arc needs a number." if external_guests and not external_guest_count
                   else "Add the safety officer's zID and phone too." if safety_officer_name
                   and not (safety_officer_zid and safety_officer_phone) else None)
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        booking = RoomBooking(guild_id=interaction.guild.id, submitter_id=interaction.user.id,
                              event_name=event_name, event_type=event_type, date=event_date,
                              start_time=start_time.strip(), end_time=end_time.strip(), description=description,
                              max_attendees=max_attendees, external_guests=external_guests,
                              external_guest_count=external_guest_count, preferred_location=location,
                              room_requirements=room_requirements, contact_name=full_name, contact_zid=zid,
                              contact_phone=phone, club_position=position, safety_officer=safety_officer_name,
                              safety_officer_zid=safety_officer_zid, safety_officer_phone=safety_officer_phone,
                              loud_music=loud_music, sponsorship=sponsorship, ticketing=ticketing,
                              other_clubs=other_clubs, flexible_dates=flexible_dates, repeating=repeating,
                              campus=campus)
        late = is_late_arc_submission(booking)
        summary = self.room_embed(booking)
        if not await confirm_policy(interaction, "ROOM_BOOKING", summary):
            return

        await database.room_bookings.insert(booking)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "room_booking", booking.id, event_name)
        await notify_execs(self.bot, interaction.guild.id, f"New Room Booking: {event_name}",
                           f"From {interaction.user.mention} for {event_date:%a %d %b %Y}. `{booking.id}`"
                           + (" ⚠️ URGENT: less than 7 business days until the event." if late else "")
                           + f"\nReview with `/requests room_list`, approve with `/requests room_accept {booking.id}`.")
        await interaction.followup.send(embed=success_embed(
            f"Room booking `{booking.id}` submitted."
            + ("\n⚠️ This is less than 7 business days away, so Arc may not process it in time." if late else "")))

    @staticmethod
    def room_embed(b: RoomBooking) -> Embed:
        embed = Embed(title=f"Room booking: {b.event_name}", description=b.description[:4096], color=PORTAL_COLOR)
        embed.add_field(name="When", value=f"{b.date:%a %d %b %Y}, {b.start_time}–{b.end_time}")
        embed.add_field(name="Type", value=b.event_type)
        embed.add_field(name="Preferred location", value=status_label(b.preferred_location))
        embed.add_field(name="Max attendees", value=str(b.max_attendees))
        if b.contact_name:
            embed.add_field(name="Contact", value=f"{b.contact_name} ({b.club_position}), {b.contact_zid}, {b.contact_phone}"[:1024])
        if b.safety_officer or b.contact_name:
            officer = " ".join(filter(None, [b.safety_officer, b.safety_officer_zid, b.safety_officer_phone]))
            embed.add_field(name="Safety officer", value=(officer or "The contact")[:1024])
        if b.campus:
            embed.add_field(name="Campus", value=b.campus)
        embed.add_field(name="Requirements", value=b.room_requirements[:1024], inline=False)
        if b.external_guests:
            embed.add_field(name=f"External guests ({b.external_guest_count or '?'})", value=b.external_guests[:1024], inline=False)
        for name, value in (("Other clubs", b.other_clubs), ("Flexible on", b.flexible_dates), ("Repeats", b.repeating),
                            ("Sponsorship", b.sponsorship), ("Ticketing", b.ticketing)):
            if value:
                embed.add_field(name=name, value=value[:1024], inline=False)
        if b.loud_music:
            embed.add_field(name="Loud music", value="Yes")
        if b.arc_submission_uuid:
            embed.add_field(name="Arc form", value=f"Submitted `{b.arc_submission_uuid}`")
        embed.add_field(name="Status", value=status_label(b.status))
        if b.assigned_room:
            embed.add_field(name="Room", value=b.assigned_room)
        if is_late_arc_submission(b):
            embed.add_field(name="⚠️ Late", value="Less than 7 business days until the event.")
        embed.set_footer(text=f"Booking {b.id} by user {b.submitter_id}")
        return embed

    @app_commands.command(name="room_list", description="List room bookings (yours, unless you're an exec).")
    @app_commands.guild_only()
    async def room_list(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        bookings = await database.room_bookings.list(
            interaction.guild.id,
            None if include_closed else ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION", "SUBMITTED_TO_ARC", "APPROVED"],
            None if exec_ else interaction.user.id)

        async def pages() -> PageGenerator:
            for b in sorted(bookings, key=lambda b: b.date):
                yield Page(name=f"{b.event_name} ({status_label(b.status)}) `{b.id}`",
                           value=f"{b.date:%a %d %b %Y} {b.start_time}–{b.end_time}, {status_label(b.preferred_location)}"
                                 + (f"\nRoom: {b.assigned_room}" if b.assigned_room else "")
                                 + ("\n⚠️ Less than 7 business days away" if is_late_arc_submission(b) else "")
                                 + f"\nBy <@{b.submitter_id}>")
        view = await PaginationView.create(interaction, pages(), title="Room bookings", ephemeral=True)
        await view.wait()

    @app_commands.command(name="room_status", description="Change a room booking's status.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(status=choices(ROOM_STATUSES))
    @app_commands.autocomplete(request_id=room_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def room_status(self, interaction: Interaction, request_id: str, status: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        old = await database.room_bookings.get(interaction.guild.id, request_id)
        fields: dict = {"status": status}
        if status == "SUBMITTED_TO_ARC":
            fields["submitted_to_arc_at"] = now()
        booking = await database.room_bookings.set_fields(interaction.guild.id, request_id, fields)
        if old is None or booking is None:
            await interaction.followup.send(embed=error_embed("Booking not found."))
            return
        await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", "room_booking", request_id,
                    f"{old.status} -> {status}")
        if booking.submitter_id != interaction.user.id:
            await notify_user(self.bot, booking.submitter_id, f"Room booking: {booking.event_name}",
                              f"Status changed to {status_label(status)}.")
        await interaction.followup.send(embed=self.room_embed(booking))

    @app_commands.command(name="room_accept", description="Approve a room booking and submit Arc's booking form for it.",
                          extras={"permission": Permission.EXEC})
    @app_commands.autocomplete(request_id=room_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def room_accept(self, interaction: Interaction, request_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        booking = await database.room_bookings.get(gid, request_id)
        if booking is None:
            await interaction.followup.send(embed=error_embed("Booking not found."))
            return
        open_statuses = ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION"]
        if booking.status not in open_statuses:
            await interaction.followup.send(embed=error_embed(f"This booking is already {status_label(booking.status)}."))
            return
        rubric = await database.rubrics.get_by_id(gid)
        try:
            answers = arc_room_answers(booking)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(f"{e} Use `/requests room_status` to track it by hand."))
            return
        if rubric is None:
            await interaction.followup.send(embed=error_embed(
                "Run `/rubric setup` first, Arc's form is submitted with the club's Rubric login."))
            return

        view = ConfirmView(interaction.user.id)
        await interaction.followup.send(content="Submit this to Arc's booking form?", embed=self.room_embed(booking),
                                        view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=error_embed("Cancelled, nothing was sent to Arc."), ephemeral=True)
            return
        # claim it first so two execs can't both send it, Arc denies duplicate requests
        claimed = await database.room_bookings.set_fields(gid, request_id, {"status": "SUBMITTED_TO_ARC"}, open_statuses)
        if claimed is None:
            await interaction.followup.send(embed=error_embed("This booking was just changed, check it and try again."))
            return
        old_status = booking.status
        try:
            uuid = await submit_form(rubric.session_id, rubric.society_id, ARC_ROOM_FORM_ID, answers)
        except (RubricAPIError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            await database.room_bookings.set_fields(gid, request_id, {"status": old_status})
            await interaction.followup.send(embed=error_embed(f"Arc's form wasn't submitted: {e}"))
            return
        booking = await database.room_bookings.set_fields(
            gid, request_id, {"submitted_to_arc_at": now(), "arc_submission_uuid": uuid}) or claimed
        await audit(gid, interaction.user.id, "STATUS_CHANGE", "room_booking", request_id,
                    f"{old_status} -> SUBMITTED_TO_ARC (form {uuid})")
        if booking.submitter_id != interaction.user.id:
            await notify_user(self.bot, booking.submitter_id, f"Room booking: {booking.event_name}",
                              "Approved by the execs and submitted to Arc. You'll hear back once Arc confirms a room.")
        await interaction.followup.send(embed=self.room_embed(booking))

    @app_commands.command(name="room_assign", description="Record the room Arc gave you (once approved).")
    @app_commands.autocomplete(request_id=room_autocomplete)
    @app_commands.guild_only()
    async def room_assign(self, interaction: Interaction, request_id: str, room: app_commands.Range[str, 0, 200] = ""):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        booking = await database.room_bookings.get(interaction.guild.id, request_id)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        if booking is None or (booking.submitter_id != interaction.user.id and not exec_):
            await interaction.followup.send(embed=error_embed("Booking not found."))
            return
        if booking.status not in ("APPROVED", "COMPLETED"):
            await interaction.followup.send(embed=error_embed("A room can only be recorded once the booking is approved."))
            return
        fields: dict = {"assigned_room": room.strip() or None}
        if exec_ and room.strip() and booking.status == "APPROVED":
            fields["status"] = "COMPLETED"
        booking = await database.room_bookings.set_fields(interaction.guild.id, request_id, fields, ["APPROVED", "COMPLETED"])
        if booking is None:
            await interaction.followup.send(embed=error_embed("This booking was just changed, try again."))
            return
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "room_booking", request_id, f"room {room}")
        if booking.submitter_id != interaction.user.id and room.strip():
            await notify_user(self.bot, booking.submitter_id, f"Room booking: {booking.event_name}",
                              f"Room confirmed as {room}." + (" Marked completed." if "status" in fields else ""))
        await interaction.followup.send(embed=self.room_embed(booking))

    @app_commands.command(name="find_rooms", description="Find UNSW rooms free for a whole time slot (from Freerooms).")
    @app_commands.describe(date="YYYY-MM-DD", start_time="HH:MM, e.g. 18:00", end_time="HH:MM, same day",
                           min_capacity="Fits at least this many people", room_type="Kind of room",
                           campus_side="Upper or lower campus")
    @app_commands.choices(room_type=[app_commands.Choice(name=v, value=k) for k, v in ROOM_USAGES.items()])
    @app_commands.guild_only()
    async def find_rooms(self, interaction: Interaction, date: str, start_time: str, end_time: str,
                         min_capacity: app_commands.Range[int, 1] | None = None, room_type: str | None = None,
                         campus_side: Literal["upper", "lower"] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            start, end = parse_local(f"{date} {start_time}"), parse_local(f"{date} {end_time}")
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(f"{e}. Use YYYY-MM-DD and HH:MM."))
            return
        if end <= start:
            await interaction.followup.send(embed=error_embed("The end time must be after the start time, on the same day."))
            return
        try:
            rooms = await fetch_free_rooms(start, end, min_capacity, room_type, campus_side)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await interaction.followup.send(embed=error_embed("Couldn't reach Freerooms, try again later."))
            return

        async def pages() -> PageGenerator:
            for room_id, name in rooms.items():
                yield Page(name=name, value=f"`{room_id}`, [timetable](https://freerooms.devsoc.app/room/{room_id})")
        view = await PaginationView.create(
            interaction, pages(), title=f"{len(rooms)} free rooms",
            description=f"{start:%a %d %b %Y}, {start:%H:%M}–{end:%H:%M}"
                        + (f", {min_capacity}+ people" if min_capacity else "")
                        + "\nUNSW timetable data only; Arc still has to approve the booking.",
            no_results_msg="No rooms free for that whole slot.", ephemeral=True)
        await view.wait()

    @app_commands.command(name="print", description="Request printing through Arc (costed at Arc's rates).")
    @app_commands.describe(file="Print-ready PDF or Word file", copies="Number of copies", pages="Pages per copy",
                           pickup="When you'll collect it, YYYY-MM-DD HH:MM")
    @app_commands.guild_only()
    async def print_(self, interaction: Interaction, file: Attachment,
                     copies: app_commands.Range[int, 1, 5000], pages: app_commands.Range[int, 1, 5000], pickup: str,
                     paper_size: Literal["A4", "A3"] = "A4", sides: Literal["SINGLE", "DOUBLE"] = "SINGLE",
                     colour: Literal["BW", "COLOUR"] = "BW", details: app_commands.Range[str, 1, 1000] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not file.filename.lower().endswith((".pdf", ".doc", ".docx")):
            await interaction.followup.send(embed=error_embed("The file must be a PDF or Word document."))
            return
        try:
            pickup_at = parse_local(pickup)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return

        request = PrintRequest(guild_id=interaction.guild.id, submitter_id=interaction.user.id,
                               file_name=file.filename, pickup_at=pickup_at, quantity=copies, pages=pages,
                               paper_size=paper_size, sided=sides, colour=colour, details=details,
                               cost=print_cost(paper_size, sides, colour, pages, copies))
        tier, allowance, spent = await print_allowance(interaction.guild.id)
        summary = self.print_embed(request)
        summary.add_field(name="Allowance", value=f"${allowance - spent:.2f} of ${allowance:.2f} left ({tier.title()} tier)")
        if not await confirm_policy(interaction, "PRINTING", summary):
            return

        body = (f"From {interaction.user.mention}: {copies}× {pages}pp {paper_size} "
                f"{'Colour' if colour == 'COLOUR' else 'B&W'}, est. ${request.cost:.2f}. `{request.id}`")
        # the exec channel keeps the file, so the bot doesn't store it
        request.file_message_url = await notify_execs(
            self.bot, interaction.guild.id, f"New Printing Request from {interaction.user.display_name}", body,
            file=await file.to_file())
        if request.file_message_url is None:
            await interaction.followup.send(embed=error_embed("Printing needs an exec channel, ask an exec to run `/exec set_channels`."))
            return
        await database.print_requests.insert(request)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "print_request", request.id, file.filename)
        await interaction.followup.send(embed=success_embed(f"Print request `{request.id}` submitted, est. ${request.cost:.2f}."))

    @staticmethod
    def print_embed(r: PrintRequest) -> Embed:
        embed = Embed(title=f"Printing: {r.file_name}", color=PORTAL_COLOR)
        embed.add_field(name="Job", value=f"{r.quantity}× {r.pages} pages, {r.paper_size}, "
                                          f"{'double' if r.sided == 'DOUBLE' else 'single'}-sided, "
                                          f"{'colour' if r.colour == 'COLOUR' else 'B&W'}")
        embed.add_field(name="Cost", value=f"${r.cost:.2f}")
        embed.add_field(name="Pickup", value=fmt_dt(local(r.pickup_at)))
        embed.add_field(name="Status", value=status_label(r.status))
        if r.details:
            embed.add_field(name="Details", value=r.details[:1024], inline=False)
        if r.file_message_url:
            embed.add_field(name="File", value=f"[In the exec channel]({r.file_message_url})")
        embed.set_footer(text=f"Request {r.id}")
        return embed

    @app_commands.command(name="print_list", description="List print requests (yours, unless you're an exec).")
    @app_commands.guild_only()
    async def print_list(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        requests = await database.print_requests.list(
            interaction.guild.id,
            None if include_closed else ["PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "SUBMITTED"],
            None if exec_ else interaction.user.id)

        async def pages() -> PageGenerator:
            for r in requests:
                yield Page(name=f"{r.file_name} ({status_label(r.status)}) `{r.id}`",
                           value=f"{r.quantity}× {r.pages}pp {r.paper_size} {r.colour}, ${r.cost:.2f}"
                                 f"\nPickup {fmt_dt(local(r.pickup_at))}, by <@{r.submitter_id}>"
                                 + (f"\n[File]({r.file_message_url})" if r.file_message_url else ""))
        view = await PaginationView.create(interaction, pages(), title="Print requests", ephemeral=True)
        await view.wait()

    @app_commands.command(name="print_action", description="Approve, reject or progress a print request.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(action=[app_commands.Choice(name=a.replace("_", " "), value=a) for a in PRINT_ACTIONS])
    @app_commands.autocomplete(request_id=print_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def print_action(self, interaction: Interaction, request_id: str, action: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        from_status, to_status, message = PRINT_ACTIONS[action]
        fields: dict = {"status": to_status}
        if action in ("approve", "reject"):
            fields["decided_by"] = interaction.user.id
        request = await database.print_requests.set_fields(interaction.guild.id, request_id, fields, [from_status])
        if request is None:
            await interaction.followup.send(embed=error_embed(
                f"Request not found, or it's no longer {status_label(from_status)}."))
            return
        await audit(interaction.guild.id, interaction.user.id,
                    "APPROVE" if action == "approve" else "REJECT" if action == "reject" else "STATUS_CHANGE",
                    "print_request", request_id, f"{from_status} -> {to_status}")
        await notify_user(self.bot, request.submitter_id, f"Printing: {request.file_name}",
                          f"Your print request is {message}.")
        await interaction.followup.send(embed=self.print_embed(request))

    @app_commands.command(name="print_allowance", description="Show this year's Arc printing allowance.")
    @app_commands.guild_only()
    async def print_allowance_(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        tier, allowance, spent = await print_allowance(interaction.guild.id)
        await interaction.followup.send(embed=Embed(
            title="Printing allowance", color=PORTAL_COLOR,
            description=f"**{tier.title()}** tier (from Rubric member count)"
                        f"\nAllowance: ${allowance:.2f}\nSpent this year: ${spent:.2f}"
                        f"\nRemaining: ${allowance - spent:.2f}"))

    @app_commands.command(name="delete", description="Delete a request (yours while it's open, or any as an exec).")
    @app_commands.guild_only()
    async def delete(self, interaction: Interaction, kind: Literal["content", "room_booking", "print"], request_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        collection, open_statuses = {
            "content": (database.content_requests, ["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "AWAITING_INFORMATION"]),
            "room_booking": (database.room_bookings, ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION", "SUBMITTED_TO_ARC"]),
            "print": (database.print_requests, ["PENDING_APPROVAL"]),
        }[kind]
        request = await collection.get(interaction.guild.id, request_id)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        if request is None or not (exec_ or (request.submitter_id == interaction.user.id and request.status in open_statuses)):
            await interaction.followup.send(embed=error_embed("Request not found, or you can't delete it anymore."))
            return
        await collection.delete(interaction.guild.id, request_id)
        await audit(interaction.guild.id, interaction.user.id, "DELETE", kind, request_id, status_label(request.status))
        if request.submitter_id != interaction.user.id:
            await notify_user(self.bot, request.submitter_id, "Request deleted",
                              f"Your {kind.replace('_', ' ')} request `{request_id}` was deleted by an executive.")
        await interaction.followup.send(embed=success_embed("Request deleted."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Requests(bot))
