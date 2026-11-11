from functools import partial
import logging
from typing import Any, Literal, cast

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from discord import (app_commands, AllowedMentions, Attachment, ButtonStyle, Embed, Interaction, Object, Thread, TextChannel,
                     HTTPException)
from discord import WebhookMessage
from discord.abc import Messageable
from discord.ui import Button, View, button
from utils.categories import SOCIETY
from discord.ext import commands

from database import database, Permission, ContentRequest, RoomBooking, PrintRequest, BankAccount, ExecDetails
from database.portal import PolicyKind
from utils.embeds import error_embed, success_embed
from utils.permissions import has_permission, user_has_permission
from utils.society.rubric import fetch_specific_event, submit_form, upload_file, event_id_problem, RubricAPIError
from utils.society.grant_submissions import RUBRIC_ERRORS
from utils.society.society import PortfolioOptionalInput, recent_event_ids
from utils.society.portal import require_rubric
from utils.society.portal import (
    now, local, fmt_dt, parse_local, parse_date, urgency, URGENCY_STAGES, is_late_arc_submission,
    print_cost, print_allowance, policy_lines, notify_user, notify_execs, audit, status_label,
    sync_content_post, content_embed, content_autocomplete, room_autocomplete, print_autocomplete,
    PORTAL_COLOR, ROOM_USAGES, fetch_free_rooms, live_thread, clean_zid, valid_phone, NOT_NOTIFIED, NO_THREAD,
    ARC_PRINT_FORM_ID, arc_print_answers, ARC_ROOM_FORM_ID, ARC_EVENT_TYPES, ARC_CAMPUSES, parse_hhmm, arc_room_answers,
)
import asyncio
import aiohttp
from views import PaginationView, PageGenerator, Page
from views.portal import ConfirmView
from modals.society import content_form, print_form, room_form
from utils.society.portal import location_autocomplete

CONTENT_STATUSES = ["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "AWAITING_INFORMATION", "COMPLETED", "CANCELLED"]
ROOM_STATUSES = ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION", "SUBMITTED_TO_ARC",
                 "APPROVED", "REJECTED", "COMPLETED"]
ROOM_LOCATIONS = ["LECTURE_THEATRE", "CATS_ROOM", "SECLAB", "ROUNDHOUSE", "OUTDOOR_SPACE", "OTHER"]
PRINT_ACTIONS = {
    "approve": ("PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "approved and submitted to Arc"),
    "reject": ("PENDING_APPROVAL", "REJECTED", "rejected"),
    "mark_submitted": ("PENDING_ARC_SUBMISSION", "SUBMITTED", "submitted to Arc"),
    "mark_ready": ("SUBMITTED", "READY_FOR_PICKUP", "ready to collect from the Arc Front Desk"),
}
OPEN_CONTENT = ["SUBMITTED", "AWAITING_INFORMATION", "IN_PROGRESS", "ASSIGNED"]
UNSENT_ROOMS = ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION"]
OPEN_ROOMS = [*UNSENT_ROOMS, "SUBMITTED_TO_ARC", "APPROVED"]
OPEN_PRINTS = ["PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "SUBMITTED"]
# rooms can only reach "submitted to arc" by actually sending the form
ROOM_QUEUE_STATUSES = ["UNDER_REVIEW", "WAITING_ON_INFORMATION", "APPROVED", "REJECTED", "COMPLETED"]
QUEUE_PERMISSIONS = {"content": Permission.EVENT, "rooms": Permission.EXEC, "prints": Permission.EXEC}
DANGER_LABELS = {"Reject", "Rejected", "Cancelled"}
MAX_PRINT_COUNT = 5000
REMINDER_INTERVAL_MINUTES = 10

async def exec_channel_file(bot: commands.Bot, jump_url: str | None) -> tuple[bytes, str]:
    # print files only live on their exec channel message
    channel_id, message_id = map(int, (jump_url or "").split("/")[-2:])
    channel = bot.get_channel(channel_id)
    if not isinstance(channel, TextChannel):
        raise ValueError("the exec channel holding the file is gone")
    attachments = (await channel.fetch_message(message_id)).attachments
    if not attachments:
        raise ValueError("the exec channel message no longer has the file")
    return await attachments[0].read(), attachments[0].filename


def choices(values: list[str]) -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=status_label(v), value=v) for v in values]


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


async def queue_items(kind: str, guild_id: int) -> list:
    if kind == "content":
        return sorted(await database.content_requests.list(guild_id, OPEN_CONTENT), key=lambda r: r.deadline)
    if kind == "rooms":
        return sorted(await database.room_bookings.list(guild_id, OPEN_ROOMS), key=lambda b: b.date)
    return await database.print_requests.list(guild_id, OPEN_PRINTS)


class _Panel(View):
    async def on_error(self, interaction: Interaction, error: Exception, item) -> None:
        logging.error(f"Requests panel button failed: {error!r}", exc_info=error)
        target = interaction.extras.get("submit_interaction", interaction)  # a form's spinner needs clearing, not the button
        send = target.followup.send if target.response.is_done() else target.response.send_message
        await send(embed=error_embed("Something went wrong, try again."), ephemeral=True)


class RequestPanel(_Panel):
    """Anyone can use it, each button opens the same flow as its slash command."""
    def __init__(self, cog: "Requests"):
        super().__init__(timeout=None)
        self.cog = cog

    @button(label="Content", emoji="🎨", style=ButtonStyle.primary, custom_id="requests:new:content")
    async def new_content(self, interaction: Interaction, _: Button):
        await self.cog.submit_content(interaction, None)

    @button(label="Room booking", emoji="🏫", style=ButtonStyle.primary, custom_id="requests:new:room")
    async def new_room(self, interaction: Interaction, _: Button):
        await cast(Any, self.cog.room_booking.callback)(self.cog, interaction)

    @button(label="Printing", emoji="🖨️", style=ButtonStyle.primary, custom_id="requests:new:print")
    async def new_print(self, interaction: Interaction, _: Button):
        await self.cog.print_from_form(interaction)


class QueuePanel(_Panel):
    def __init__(self, cog: "Requests"):
        super().__init__(timeout=None)
        self.cog = cog

    async def set_counts(self, guild_id: int) -> None:
        for kind, item in (("content", self.content_queue), ("rooms", self.rooms_queue), ("prints", self.prints_queue)):
            item.label = f"{kind.title()} ({len(await queue_items(kind, guild_id))})"

    async def _open(self, interaction: Interaction, kind: str) -> None:
        assert interaction.guild is not None
        # the slash commands' permission checks don't run when called from a button
        if not await user_has_permission(interaction, QUEUE_PERMISSIONS[kind]):
            await interaction.response.send_message(embed=error_embed("You don't have permission for this queue."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        browser = QueueBrowser(self.cog, kind, await queue_items(kind, interaction.guild.id))
        browser.message = await interaction.followup.send(embed=browser.embed(), view=browser, ephemeral=True, wait=True)
        # shortcut: counts only refresh when someone clicks, store the message and edit it on changes if they need to be live
        panel = QueuePanel(self.cog)
        await panel.set_counts(interaction.guild.id)
        if interaction.message is not None:
            try:
                await interaction.message.edit(view=panel)
            except HTTPException:
                logging.warning("Couldn't refresh the requests queue panel")

    @button(label="Content", style=ButtonStyle.primary, custom_id="requests:queue:content")
    async def content_queue(self, interaction: Interaction, _: Button):
        await self._open(interaction, "content")

    @button(label="Rooms", style=ButtonStyle.primary, custom_id="requests:queue:rooms")
    async def rooms_queue(self, interaction: Interaction, _: Button):
        await self._open(interaction, "rooms")

    @button(label="Prints", style=ButtonStyle.primary, custom_id="requests:queue:prints")
    async def prints_queue(self, interaction: Interaction, _: Button):
        await self._open(interaction, "prints")


class QueueBrowser(_Panel):
    """One team member's private walk through a queue, the buttons run the existing slash commands."""
    def __init__(self, cog: "Requests", kind: str, items: list):
        super().__init__(timeout=840)  # discord stops letting us edit an ephemeral message after 15 minutes
        self.cog, self.kind, self.items, self.index = cog, kind, items, 0
        self.message: WebhookMessage | None = None
        self.busy = False
        self.render()

    async def interaction_check(self, interaction: Interaction) -> bool:
        if await user_has_permission(interaction, QUEUE_PERMISSIONS[self.kind]):
            return True
        await interaction.response.send_message(embed=error_embed("You don't have permission for this queue."), ephemeral=True)
        return False

    def embed(self) -> Embed:
        if not self.items:
            return Embed(title=f"{self.kind.title()} queue", description="Nothing waiting.", color=PORTAL_COLOR)
        item = self.items[self.index]
        embed = (content_embed(item, f"<@{item.submitter_id}>") if self.kind == "content"
                 else self.cog.room_embed(item) if self.kind == "rooms" else self.cog.print_embed(item))
        return embed.set_footer(text=f"{embed.footer.text} · {self.index + 1} of {len(self.items)}")

    def actions(self, item) -> list[tuple[str, app_commands.Command, tuple]]:
        cog = self.cog
        if self.kind == "content":
            return [(status_label(s).capitalize(), cog.content_status, (item.id, s)) for s in CONTENT_STATUSES if s != item.status]
        if self.kind == "rooms":
            return ([("Send to Arc", cog.room_accept, (item.id,))] if item.status in UNSENT_ROOMS else []) + [
                (status_label(s).capitalize(), cog.room_status, (item.id, s)) for s in ROOM_QUEUE_STATUSES
                if s != item.status and (s != "APPROVED" or item.status == "SUBMITTED_TO_ARC")]
        return [(action.replace("_", " ").capitalize(), cog.print_action, (item.id, action))
                for action, (from_status, _, _) in PRINT_ACTIONS.items() if from_status == item.status]

    def render(self) -> None:
        self.clear_items()
        if not self.items:
            return
        for label, command, args in self.actions(self.items[self.index]):
            action = Button(label=label, style=ButtonStyle.danger if label in DANGER_LABELS else ButtonStyle.secondary)
            action.callback = self._runner(action, command, args)
            self.add_item(action)
        if len(self.items) > 1:
            for label, step, disabled in (("Back", -1, self.index == 0), ("Next", 1, self.index == len(self.items) - 1)):
                nav = Button(label=label, style=ButtonStyle.primary, disabled=disabled, row=4)
                nav.callback = self._stepper(step)
                self.add_item(nav)

    def _stepper(self, step: int):
        async def click(interaction: Interaction):
            if self.busy:
                await interaction.response.defer()
                return
            self.index += step
            self.render()
            await interaction.response.edit_message(embed=self.embed(), view=self)
        return click

    async def _redraw(self) -> None:
        if self.message is None:
            return
        try:
            await self.message.edit(embed=self.embed(), view=self)
        except HTTPException:
            logging.warning("Couldn't refresh a requests queue message")

    def _runner(self, pressed: Button, command: app_commands.Command, args: tuple):
        async def click(interaction: Interaction):
            assert interaction.guild is not None
            # set before any await, the buttons only grey out once discord has the edit
            if self.busy:
                await interaction.response.defer()
                return
            self.busy = True
            for child in self.children:
                if isinstance(child, Button):
                    child.disabled = True
            pressed.label = "Working..."
            # not awaited first: the command has to acknowledge the press within 3 seconds
            locking = asyncio.create_task(self._redraw())
            try:
                await cast(Any, command.callback)(self.cog, interaction, *args)
            finally:
                await locking
                self.items = await queue_items(self.kind, interaction.guild.id)
                self.index = min(self.index, max(len(self.items) - 1, 0))
                self.busy = False
                self.render()
                await self._redraw()
        return click


class Requests(commands.GroupCog, name="requests", description="Content, room booking and printing requests", group_extras={"category": SOCIETY}):
    content_group = app_commands.Group(name="content", description="Graphics, blurbs and Rubric events")
    room_group = app_commands.Group(name="room", description="Room bookings")
    print_group = app_commands.Group(name="print", description="Printing through Arc")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    async def cog_load(self):
        self.scheduler.add_job(self.send_reminders, "interval", minutes=REMINDER_INTERVAL_MINUTES,
                               id="content_reminders", replace_existing=True)
        self.scheduler.start()
        # panels have to be re-registered every start or their buttons die with the old process
        self.bot.add_view(RequestPanel(self))
        self.bot.add_view(QueuePanel(self))

    async def cog_unload(self):
        self.scheduler.shutdown(wait=False)

    @app_commands.command(name="panel", description="Post a button panel for making requests, or for teams to work through them.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(kind="members: anyone can make a request. exec: open queues for each team.")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def panel(self, interaction: Interaction, kind: Literal["members", "exec"]):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        if not isinstance(interaction.channel, Messageable):
            await interaction.followup.send(embed=error_embed("Can't send messages in this channel."))
            return
        if kind == "members":
            view: View = RequestPanel(self)
            embed = Embed(title="Make a request", color=PORTAL_COLOR,
                          description="🎨 **Content**: graphics, blurbs and Rubric events\n🏫 **Room booking**: book a room through Arc"
                                      "\n🖨️ **Printing**: print through Arc\n\nPress a button to fill in the form.")
        else:
            view = QueuePanel(self)
            await view.set_counts(interaction.guild.id)
            embed = Embed(title="Requests queue", color=PORTAL_COLOR,
                          description="Open a queue to work through it. Only you see what opens, and your team's permissions apply.")
        try:
            await interaction.channel.send(embed=embed, view=view)
        except HTTPException:
            await interaction.followup.send(embed=error_embed("I can't post in this channel, check my permissions."))
            return
        await interaction.followup.send(embed=success_embed("Panel posted."))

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
                text = (f"{ping}:alarm_clock: Content for **{request.event_name}**: "
                        + (f"overdue (it was due {due})." if URGENCY_STAGES[stage] == "overdue"
                           else f"{label.lower()} ({due})."))
                try:
                    channel = await live_thread(self.bot, request.thread_id) or self.bot.get_channel(config.events_channel_id)
                    if isinstance(channel, (Thread, TextChannel)):
                        # the event name is member-written, only the role we meant may be pinged
                        await channel.send(text, allowed_mentions=AllowedMentions(
                            everyone=False, users=False, roles=[Object(role_id)] if role_id else False))
                except HTTPException:
                    logging.warning(f"Couldn't send reminder for content request {request.id}")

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
            embed.add_field(name=":warning: Late", value="Less than 7 business days until the event.")
        embed.set_footer(text=f"Booking {b.id} by user {b.submitter_id}")
        return embed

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
        if r.arc_submission_uuid:
            embed.add_field(name="Arc form", value=f"Submitted `{r.arc_submission_uuid}`")
        embed.set_footer(text=f"Request {r.id}")
        return embed

    @app_commands.command(name="delete", description="Delete a request (yours while it's open, or any as an exec).")
    @app_commands.guild_only()
    async def delete(self, interaction: Interaction, request_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        kinds = {
            "content": (database.content_requests, OPEN_CONTENT),
            "room_booking": (database.room_bookings, ["SUBMITTED", "UNDER_REVIEW", "WAITING_ON_INFORMATION"]),  # once at Arc it stays live there
            "print": (database.print_requests, ["PENDING_APPROVAL"]),
        }
        for kind, (collection, open_statuses) in kinds.items():
            if (request := await collection.get(interaction.guild.id, request_id)) is not None:
                break
        else:
            await interaction.followup.send(embed=error_embed("Request not found, or you can't delete it anymore."))
            return
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        if not (exec_ or (request.submitter_id == interaction.user.id and request.status in open_statuses)):
            await interaction.followup.send(embed=error_embed("Request not found, or you can't delete it anymore."))
            return
        await collection.delete(interaction.guild.id, request_id)
        await audit(interaction.guild.id, interaction.user.id, "DELETE", kind, request_id, status_label(request.status))
        if request.submitter_id != interaction.user.id:
            await notify_user(self.bot, request.guild_id, request.submitter_id, "Request deleted",
                              f"Your {kind.replace('_', ' ')} request `{request_id}` was deleted by an executive.")
        await interaction.followup.send(embed=success_embed("Request deleted."))

    @content_group.command(name="submit", description="Request graphics/blurb/Rubric event for an event.")
    @app_commands.describe(location="UNSW building or room, or type any address",
                           portfolio="Portfolio running the event (its role gets deadline reminders)")
    @app_commands.autocomplete(location=location_autocomplete)
    @app_commands.guild_only()
    async def content(self, interaction: Interaction, location: app_commands.Range[str, 1, 200], banner: bool = True, blurb: bool = True, rubric_event: bool = False,
                      portfolio: PortfolioOptionalInput = None):
        await self.submit_content(interaction, location, banner, blurb, rubric_event, portfolio)

    async def submit_content(self, interaction: Interaction, location: str | None, banner: bool = True, blurb: bool = True,
                             rubric_event: bool = False, portfolio: str | None = None):
        """location None: the form asks for it and the yes/no options too."""
        assert interaction.guild is not None
        form = content_form(ask_options=location is None)
        await form.send(interaction, retry=partial(self.submit_content, location=location, banner=banner, blurb=blurb, rubric_event=rubric_event, portfolio=portfolio))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        assert interaction.guild is not None
        event_name, start, end = form["event_name"], form["start"], form.optional("end")
        if location is None:
            location, banner, blurb = form["location"], form["banner"] == "Yes", form["blurb"] == "Yes"
            rubric_event = form["rubric_event"] == "Yes"
        location = location.strip()
        deadline, key_points, notes = form["deadline"], form["key_points"], form.optional("notes")
        try:
            start_dt, deadline_dt = parse_local(start), parse_local(deadline)
            end_dt = parse_local(end) if end else None
        except ValueError as e:
            await form.fail(str(e))
            return
        if end_dt is not None and end_dt < start_dt:
            await form.fail("The event ends before it starts.")
            return
        if portfolio is not None:
            society = await database.society.get_by_id(interaction.guild.id)
            if society is None or portfolio not in society.portfolio_transactions:
                await form.fail(f"Portfolio {portfolio} doesn't exist.")
                return

        request = ContentRequest(guild_id=interaction.guild.id, submitter_id=interaction.user.id,
                                 event_name=event_name, start=start_dt, end=end_dt, location=location,
                                 key_points=key_points, deadline=deadline_dt, banner_required=banner,
                                 blurb_required=blurb, rubric_required=rubric_event, other_notes=notes,
                                 portfolio=portfolio)
        if not await confirm_policy(interaction, "CONTENT", content_embed(request, interaction.user.mention)):
            form.keep()
            return

        await database.content_requests.insert(request)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "content_request", request.id, event_name)
        notified = await notify_execs(self.bot, interaction.guild.id, f"New Content Request: {event_name}",
                                      f"From {interaction.user.mention}. Due {fmt_dt(deadline_dt)}. `{request.id}`")
        if rubric_event:
            await notify_execs(self.bot, interaction.guild.id, f"Rubric Event Required: {event_name}",
                               f"Attach it with `/requests content link_rubric {request.id} <event id>`.")
        posted = await sync_content_post(self.bot, request)
        await interaction.followup.send(embed=success_embed(
            f"Content request `{request.id}` submitted." + ("" if posted else NO_THREAD) + ("" if notified else NOT_NOTIFIED)),
            ephemeral=True)

    @content_group.command(name="list_content", description="List content requests (yours, unless you manage events).")
    @app_commands.guild_only()
    async def list_content(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        manager = await user_has_permission(interaction, Permission.EVENT)
        requests = await database.content_requests.list(
            interaction.guild.id, None if include_closed else OPEN_CONTENT,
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

    async def report_status(self, interaction: Interaction, kind: str, title: str, request, old_status: str,
                            status: str, detail: str = "") -> None:
        assert interaction.guild is not None
        if old_status == status and not detail:
            return
        await audit(interaction.guild.id, interaction.user.id, "STATUS_CHANGE", kind, request.id,
                    f"{old_status} -> {status}")
        if request.submitter_id != interaction.user.id:
            await notify_user(self.bot, request.guild_id, request.submitter_id, title, f"Status changed to {status_label(status)}." + detail)

    @content_group.command(name="status", description="Change a content request's status.",
                          extras={"permission": Permission.EVENT})
    @app_commands.choices(status=choices(CONTENT_STATUSES))
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def content_status(self, interaction: Interaction, request_id: str, status: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)  # without thinking, a button press replies publicly
        old = await database.content_requests.get(interaction.guild.id, request_id)
        request = await database.content_requests.set_fields(interaction.guild.id, request_id, {"status": status})
        if old is None or request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return
        await self.report_status(interaction, "content_request", f"Content request: {request.event_name}", request,
                                 old.status, status)
        await sync_content_post(self.bot, request,
                                f"Status changed to **{status_label(status)}** by {interaction.user.mention}.")
        await interaction.followup.send(embed=success_embed(f"Status set to {status_label(status)}."))

    @content_group.command(name="deliver", description="Upload the finished banner and/or blurb.",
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
        request = await database.content_requests.get(interaction.guild.id, request_id)
        if request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return
        fields: dict = {}
        if banner is not None:
            try:
                thread = await live_thread(self.bot, request.thread_id)
            except HTTPException:  # e.g. a locked thread the bot can't unarchive
                thread = None
            if thread is None:
                await interaction.followup.send(embed=error_embed(
                    "This request has no thread I can post the banner in, so nothing was saved."))
                return
            # posting the file keeps it on discord, so nothing else needs storing
            await thread.send(f"Banner from {interaction.user.mention}", file=await banner.to_file())
            fields["banner_done"] = True
        if blurb is not None:
            fields["finished_blurb"] = blurb.strip() or None
        request = await database.content_requests.set_fields(interaction.guild.id, request_id, fields)
        if request is None:
            await interaction.followup.send(embed=error_embed("Request not found."))
            return

        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "content_request", request_id, "deliverables")
        await notify_user(self.bot, request.guild_id, request.submitter_id, f"Content ready: {request.event_name}",
                          "Marketing uploaded " + " and ".join(k for k, v in (("the banner", banner), ("the blurb", blurb)) if v) + ".")
        await sync_content_post(self.bot, request, f"{interaction.user.mention} updated the content.")
        await interaction.followup.send(embed=success_embed("Content delivered."))

    @content_group.command(name="link_rubric", description="Attach the Rubric event to a content request.",
                          extras={"permission": Permission.EXEC})
    @app_commands.autocomplete(request_id=content_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def content_link_rubric(self, interaction: Interaction, request_id: str, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(event_id_problem(e)))
            return
        if str(event.society_id) != rubric.society_id:
            await interaction.followup.send(embed=error_embed("You're not the owner of this event!"))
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
        await notify_user(self.bot, request.guild_id, request.submitter_id, f"Rubric event attached: {request.event_name}",
                          f"Rubric event {event_id} ({event.event_name}) was attached.")
        await sync_content_post(self.bot, request, f"{interaction.user.mention} attached the Rubric event.")
        await interaction.followup.send(embed=success_embed(
            f"Linked Rubric event {event.event_name}. Run `/event prepare {event_id}` to start its accounting."))

    @room_group.command(name="submit", description="Request a room, an exec approves it and the bot fills in Arc's form.")
    @app_commands.guild_only()
    async def room_booking(self, interaction: Interaction):
        assert interaction.guild is not None
        form = room_form(ARC_EVENT_TYPES + ["Other"], [(status_label(v), v) for v in ROOM_LOCATIONS], ARC_CAMPUSES)
        await form.send(interaction, retry=partial(self.room_booking.callback, self))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        assert interaction.guild is not None
        event_name, date, start_time, end_time = form["event_name"], form["date"], form["start_time"], form["end_time"]
        description, room_requirements = form["description"], form["room_requirements"]
        external_guests, sponsorship, ticketing = form.optional("external_guests"), form.optional("sponsorship"), form.optional("ticketing")
        other_clubs, flexible_dates, repeating = form.optional("other_clubs"), form.optional("flexible_dates"), form.optional("repeating")
        safety_officer_name, safety_officer_zid = form.optional("safety_officer_name"), form.optional("safety_officer_zid")
        safety_officer_phone = form.optional("safety_officer_phone")
        event_type, location, campus = form["event_type"], form["location"], form.optional("campus")
        loud_music = form["loud_music"] == "Yes"
        try:
            max_attendees = int(form["max_attendees"].replace(",", ""))
        except ValueError:
            max_attendees = 0
        if max_attendees < 1:
            await form.fail("Maximum attendees must be a whole number above 0, e.g. 50.")
            return
        try:
            external_guest_count = int(form["external_guest_count"].replace(",", "") or 0)
        except ValueError:
            external_guest_count = -1
        if external_guest_count < 0:
            await form.fail("External guests must be a whole number, leave it blank if there are none.")
            return
        external_guest_count = external_guest_count or None  # 0 means none, and arc's form only wants a number when there are some
        try:
            event_date = parse_date(date)
        except ValueError as e:
            await form.fail(str(e))
            return
        try:
            backwards = parse_hhmm(end_time) <= parse_hhmm(start_time)
        except ValueError:
            await form.fail("Times must be 24h HH:MM, e.g. 18:00.")
            return
        problem = ("The event date has already passed." if event_date < now().date()
                   else "The end time must be after the start time." if backwards
                   else "The safety officer's zID must be 7 digits, e.g. z1234567."
                   if safety_officer_zid and not clean_zid(safety_officer_zid)
                   else "The safety officer's phone must be a phone number."
                   if safety_officer_phone and not valid_phone(safety_officer_phone)
                   else "Add how many external guests too, Arc needs a number." if external_guests and not external_guest_count
                   else "Add the safety officer's zID and phone too." if safety_officer_name
                   and not (safety_officer_zid and safety_officer_phone) else None)
        if problem:
            await form.fail(problem)
            return
        is_exec = await user_has_permission(interaction, Permission.EXEC)
        contact: ExecDetails | BankAccount | None
        if is_exec:
            contact = exec_contact = await database.exec_details.get_by_id(interaction.user.id)
            position = exec_contact and exec_contact.position_in(interaction.guild.id)
        else:
            contact = member_contact = await database.bank_accounts.get_by_id(interaction.user.id)
            position = member_contact and member_contact.position
        if contact is None or not (contact.zid and contact.phone and position):
            await form.fail(
                f"Save your details first with `/{'exec' if is_exec else 'member'} set_details`, Arc's form needs them.")
            return
        booking = RoomBooking(guild_id=interaction.guild.id, submitter_id=interaction.user.id,
                              event_name=event_name, event_type=event_type, date=event_date,
                              start_time=start_time.strip(), end_time=end_time.strip(), description=description,
                              max_attendees=max_attendees, external_guests=external_guests,
                              external_guest_count=external_guest_count, preferred_location=location,
                              room_requirements=room_requirements, contact_name=contact.full_name, contact_zid=contact.zid,
                              contact_phone=contact.phone, club_position=position, safety_officer=safety_officer_name,
                              safety_officer_zid=safety_officer_zid, safety_officer_phone=safety_officer_phone,
                              loud_music=loud_music, sponsorship=sponsorship, ticketing=ticketing,
                              other_clubs=other_clubs, flexible_dates=flexible_dates, repeating=repeating,
                              campus=campus)
        late = is_late_arc_submission(booking)
        summary = self.room_embed(booking)
        if not await confirm_policy(interaction, "ROOM_BOOKING", summary):
            form.keep()
            return

        await database.room_bookings.insert(booking)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "room_booking", booking.id, event_name)
        notified = await notify_execs(self.bot, interaction.guild.id, f"New Room Booking: {event_name}",
                           f"From {interaction.user.mention} for {event_date:%a %d %b %Y}. `{booking.id}`"
                           + (" :warning: URGENT: less than 7 business days until the event." if late else "")
                           + f"\nReview with `/requests room list_rooms`, approve with `/requests room accept {booking.id}`.")
        await interaction.followup.send(embed=success_embed(
            f"Room booking `{booking.id}` submitted."
            + ("\n:warning: This is less than 7 business days away, so Arc may not process it in time." if late else "")
            + ("" if notified else NOT_NOTIFIED)), ephemeral=True)

    @room_group.command(name="list_rooms", description="List room bookings (yours, unless you're an exec).")
    @app_commands.guild_only()
    async def list_rooms(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        bookings = await database.room_bookings.list(
            interaction.guild.id,
            None if include_closed else OPEN_ROOMS,
            None if exec_ else interaction.user.id)

        async def pages() -> PageGenerator:
            for b in sorted(bookings, key=lambda b: b.date):
                yield Page(name=f"{b.event_name} ({status_label(b.status)}) `{b.id}`",
                           value=f"{b.date:%a %d %b %Y} {b.start_time}–{b.end_time}, {status_label(b.preferred_location)}"
                                 + (f"\nRoom: {b.assigned_room}" if b.assigned_room else "")
                                 + ("\n:warning: Less than 7 business days away" if is_late_arc_submission(b) else "")
                                 + f"\nBy <@{b.submitter_id}>")
        view = await PaginationView.create(interaction, pages(), title="Room bookings", ephemeral=True)
        await view.wait()

    @room_group.command(name="status", description="Change a room booking's status, and record the room Arc gave.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(room="The room Arc gave you, only with Approved or Completed")
    @app_commands.choices(status=choices(ROOM_STATUSES))
    @app_commands.autocomplete(request_id=room_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def room_status(self, interaction: Interaction, request_id: str, status: str,
                          room: app_commands.Range[str, 1, 200] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)  # without thinking, a button press replies publicly
        if room and status not in ("APPROVED", "COMPLETED"):
            await interaction.followup.send(embed=error_embed("A room can only be recorded once Arc has approved the booking."))
            return
        old = await database.room_bookings.get(interaction.guild.id, request_id)
        fields: dict = {"status": status}
        if room:
            fields["assigned_room"] = room.strip()
        if status == "SUBMITTED_TO_ARC":
            fields["submitted_to_arc_at"] = now()
        booking = await database.room_bookings.set_fields(interaction.guild.id, request_id, fields)
        if old is None or booking is None:
            await interaction.followup.send(embed=error_embed("Booking not found."))
            return
        await self.report_status(interaction, "room_booking", f"Room booking: {booking.event_name}", booking,
                                 old.status, status, f" Room: {room.strip()}." if room else "")
        await interaction.followup.send(embed=self.room_embed(booking))

    @room_group.command(name="accept", description="Approve a room booking and submit Arc's booking form for it.",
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
            await interaction.followup.send(embed=error_embed(f"{e} Use `/requests room status` to track it by hand."))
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
            await interaction.followup.send(embed=error_embed("This booking was just changed, check it and try again."), ephemeral=True)
            return
        old_status = booking.status
        try:
            uuid = await submit_form(rubric.session_id, rubric.society_id, ARC_ROOM_FORM_ID, answers)
        except Exception as e:
            await database.room_bookings.set_fields(gid, request_id, {"status": old_status})
            if not isinstance(e, RUBRIC_ERRORS):
                raise
            await interaction.followup.send(embed=error_embed(f"Arc's form wasn't submitted: {e}"), ephemeral=True)
            return
        booking = await database.room_bookings.set_fields(
            gid, request_id, {"submitted_to_arc_at": now(), "arc_submission_uuid": uuid}) or claimed
        await audit(gid, interaction.user.id, "STATUS_CHANGE", "room_booking", request_id,
                    f"{old_status} -> SUBMITTED_TO_ARC (form {uuid})")
        if booking.submitter_id != interaction.user.id:
            await notify_user(self.bot, booking.guild_id, booking.submitter_id, f"Room booking: {booking.event_name}",
                              "Approved by the execs and submitted to Arc. You'll hear back once Arc confirms a room.")
        await interaction.followup.send(embed=self.room_embed(booking), ephemeral=True)  # has contact details

    @room_group.command(name="find", description="Find UNSW rooms free for a whole time slot (from Freerooms).")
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

    @print_group.command(name="submit", description="Request printing through Arc (costed at Arc's rates).")
    @app_commands.describe(file="Print-ready PDF or Word file", copies="Number of copies", pages="Pages per copy",
                           pickup="When you'll collect it, YYYY-MM-DD HH:MM")
    @app_commands.guild_only()
    async def print_(self, interaction: Interaction, file: Attachment,
                     copies: app_commands.Range[int, 1, 5000], pages: app_commands.Range[int, 1, 5000], pickup: str,
                     paper_size: Literal["A4", "A3"] = "A4", sides: Literal["SINGLE", "DOUBLE"] = "SINGLE",
                     colour: Literal["BW", "COLOUR"] = "BW", details: app_commands.Range[str, 1, 1000] | None = None):
        assert interaction.guild is not None
        if not interaction.response.is_done():  # the panel's form has already deferred
            await interaction.response.defer(ephemeral=True, thinking=True)
        if not file.filename.lower().endswith((".pdf", ".doc", ".docx")):
            await interaction.followup.send(embed=error_embed("The file must be a PDF or Word document."))
            return
        try:
            pickup_at = parse_local(pickup)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        if pickup_at < now():
            await interaction.followup.send(embed=error_embed("The pickup time has already passed."))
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
            portal = await database.portal.get_or_default(interaction.guild.id)
            await interaction.followup.send(embed=error_embed(
                "Printing needs an exec channel, ask an exec to run `/exec set_channels`." if portal.exec_channel_id is None
                else "Couldn't post the file to the exec channel, it may be too large or the bot may lack access."), ephemeral=True)
            return
        await database.print_requests.insert(request)
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "print_request", request.id, file.filename)
        await interaction.followup.send(embed=success_embed(f"Print request `{request.id}` submitted, est. ${request.cost:.2f}."), ephemeral=True)
        return True

    async def print_from_form(self, interaction: Interaction):
        form = print_form()
        await form.send(interaction, retry=self.print_from_form)
        await form.wait()
        if form.submit_interaction is None:
            return
        submitted = form.submit_interaction
        try:
            copies, pages = int(form["copies"]), int(form["pages"])
        except ValueError:
            copies = pages = 0
        if not (1 <= copies <= MAX_PRINT_COUNT and 1 <= pages <= MAX_PRINT_COUNT):
            await form.fail(f"Copies and pages must be whole numbers from 1 to {MAX_PRINT_COUNT}.")
            return
        if not await cast(Any, self.print_.callback)(self, submitted, form.attachment("file"), copies, pages, form["pickup"], form["paper_size"],
                                          form["sides"], form["colour"], form.optional("details")):
            await form.fail("That print request wasn't submitted, and you'll need to attach the file again.")

    @print_group.command(name="list_prints", description="List print requests (yours, unless you're an exec).")
    @app_commands.guild_only()
    async def list_prints(self, interaction: Interaction, include_closed: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        exec_ = await user_has_permission(interaction, Permission.EXEC)
        requests = await database.print_requests.list(
            interaction.guild.id,
            None if include_closed else OPEN_PRINTS,
            None if exec_ else interaction.user.id)

        async def pages() -> PageGenerator:
            for r in requests:
                yield Page(name=f"{r.file_name} ({status_label(r.status)}) `{r.id}`",
                           value=f"{r.quantity}× {r.pages}pp {r.paper_size} {r.colour}, ${r.cost:.2f}"
                                 f"\nPickup {fmt_dt(local(r.pickup_at))}, by <@{r.submitter_id}>"
                                 + (f"\n[File]({r.file_message_url})" if r.file_message_url else ""))
        view = await PaginationView.create(interaction, pages(), title="Print requests", ephemeral=True)
        await view.wait()

    @print_group.command(name="action", description="Approve, reject or progress a print request.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(action=[app_commands.Choice(name=a.replace("_", " "), value=a) for a in PRINT_ACTIONS])
    @app_commands.autocomplete(request_id=print_autocomplete)
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def print_action(self, interaction: Interaction, request_id: str, action: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)  # without thinking, a button press replies publicly
        from_status, to_status, message = PRINT_ACTIONS[action]
        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        contact = await database.exec_details.get_by_id(interaction.user.id)
        if action == "approve" and (rubric is None or contact is None):
            await interaction.followup.send(embed=error_embed(
                "Run `/rubric setup` first, Arc's form uses the club's Rubric login." if rubric is None
                else "Save your contact details first with `/exec set_details`, they go on Arc's form."))
            return
        fields: dict = {"status": to_status}
        if action in ("approve", "reject"):
            fields["decided_by"] = interaction.user.id
        request = await database.print_requests.set_fields(interaction.guild.id, request_id, fields, [from_status])
        if request is None:
            await interaction.followup.send(embed=error_embed(
                f"Request not found, or it's no longer {status_label(from_status)}."))
            return
        if action == "approve":  # the status change above stops two execs sending it twice
            assert rubric is not None and contact is not None
            try:
                data, name = await exec_channel_file(self.bot, request.file_message_url)
                uuid = await submit_form(rubric.session_id, rubric.society_id, ARC_PRINT_FORM_ID, arc_print_answers(
                    request, interaction.guild.name, contact, await upload_file(data, name)))
            except Exception as e:
                await database.print_requests.set_fields(interaction.guild.id, request_id,
                                                         {"status": from_status, "decided_by": None})
                if not isinstance(e, (*RUBRIC_ERRORS, HTTPException, ValueError)):
                    raise
                await interaction.followup.send(embed=error_embed(f"Arc's form wasn't submitted: {e}"))
                return
            request = await database.print_requests.set_fields(
                interaction.guild.id, request_id, {"status": "SUBMITTED", "arc_submission_uuid": uuid}) or request
        await audit(interaction.guild.id, interaction.user.id,
                    "APPROVE" if action == "approve" else "REJECT" if action == "reject" else "STATUS_CHANGE",
                    "print_request", request_id, f"{from_status} -> {request.status}")
        await notify_user(self.bot, request.guild_id, request.submitter_id, f"Printing: {request.file_name}",
                          f"Your print request is {message}.")
        await interaction.followup.send(embed=self.print_embed(request))

    @print_group.command(name="allowance", description="Show this year's Arc printing allowance.")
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


async def setup(bot: commands.Bot):
    await bot.add_cog(Requests(bot))
