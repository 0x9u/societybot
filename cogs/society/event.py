from functools import partial
from discord.ext import commands
from utils.categories import SOCIETY
from discord import (app_commands, Attachment, ButtonStyle, Interaction, EntityType, PrivacyLevel, File, Guild, NotFound,
                     HTTPException, Embed, Color)
from discord.ui import Button, FileUpload, Label, Modal, View

import logging
import asyncio

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from database import database, Permission, SocietyConfig
from database.society import GRANT_WINDOW, GrantSubmission, stale_event

from utils.embeds import progress_bar, success_embed, error_embed
from utils.permissions import has_permission, user_has_permission
from utils.society.google import (GoogleHttpError, delete_file_from_drive, download_file_from_drive,
                                  create_default_google_form, generate_form_link, responses_to_excel,
                                  set_form_published)
from utils.society.rubric import fetch_specific_event, submit_event, submit_form, upload_file, event_id_problem, RubricAPIError, RubricMaybeSaved
from utils.society.grants import ACTIVITY_GRANT_FORM_ID, GRANT_CATEGORIES, GrantEvidence, activity_grant_answers
from utils.society.portal import now, parse_local, audit, sync_content_post, content_autocomplete
from utils.society.society import (export_income_and_expenditure_spreadsheet, calculate_owings, owing_line, parse_zids,
                                   verified_zids, remember_event, forget_event, event_id_autocomplete, attendance_records)
from utils.society.grant_submissions import refresh_grants, RUBRIC_ERRORS
from utils.society.portal import fmt_dt, tick, status_label
from views import PaginationView, PageGenerator, Page
from views.portal import ConfirmView
from cogs.society.attendance import qrcode_file
from cogs.society.claims import OPEN_CLAIMS
from cogs.society.requests import OPEN_CONTENT
from cogs.society.transactions import sync_ticket_income
from cogs.society.attendance import CheckInView
from database import Transaction
from discord.abc import Messageable
from utils.society.google import upload_file_to_drive
from utils.society.rubric import archive_event
from utils.society.rubric import fetch_events
from utils.society.rubric import fetch_recurring_event_details
from utils.society.society import EventIdInput, prepare_first, prepared_society
import io
from pathlib import Path
from utils.society.portal import ARC_EVENT_CAMPUS, ARC_EVENT_FORM_ID, arc_event_answers, location_autocomplete, require_rubric
from modals.society import EventForm, parse_amount
from discord.app_commands import Choice
from discord.utils import format_dt
from cogs.server.help import chunk_lines

# a series can fill a field, so few enough per page to stay under discord's 6000 per embed
EVENTS_PER_PAGE = 5
SERIES_FIELD_LIMIT = 900


GRANT_STAGES = {"submitting": "Submitting activity grant", "submitted": "Waiting on activity grant",
                "approved": "Activity grant approved", "rejected": "Activity grant rejected"}

def non_alcohol_gst(t: Transaction) -> Decimal:
    # receipts give one GST figure, so the alcohol part's share gets taken out proportionally
    amount = abs(t.amount)
    if not amount:
        return Decimal("0")
    return (abs(t.gst_amount) * (amount - t.alcohol_amount) / amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def event_stage(start: datetime | None, end: datetime | None, current: datetime, committed: bool,
                grant: GrantSubmission | None) -> str:
    if grant is not None:
        return GRANT_STAGES[grant.status]
    if committed:
        return "Committed, no activity grant"
    if start is None:
        return "Prepared (couldn't reach Rubric for its times)"
    if current < start:
        return "Upcoming"
    if end is None or current <= end:
        return "Running"
    return "Ended, waiting to be committed"


GRANT_FILE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
GRANT_FILE_ERROR = "has to be a PDF, PNG, JPG or JPEG"


def grant_file_type(attachment: Attachment) -> str | None:
    """file's mime type if arc's grant takes it, extension and what discord says must agree"""
    wanted = GRANT_FILE_TYPES.get(Path(attachment.filename).suffix.lower())
    reported = (attachment.content_type or "").split(";")[0].strip().lower()
    return wanted if wanted and reported in ("", wanted) else None


def grant_file_name(name: str) -> str | None:
    # NOTE: arc checks extension case sensitively, so photo.PNG goes as photo.png
    path = Path(name)
    return path.stem + path.suffix.lower() if path.suffix.lower() in GRANT_FILE_TYPES else None


async def stored_grant_file(file_ids: list[str]) -> tuple[bytes, str] | None:
    """(bytes, name) of newest stored file arc takes, uploads from before the type check can be anything"""
    for file_id in reversed(file_ids):
        data, name = await download_file_from_drive(file_id)
        if fixed := grant_file_name(name):
            return data.getvalue(), fixed
    return None


async def save_to_drive(attachment: Attachment, folder: str) -> str:
    return await upload_file_to_drive(io.BytesIO(await attachment.read()), attachment.filename,
                                      grant_file_type(attachment) or "image/png", folder)


async def delete_quietly(file_id: str) -> None:
    try:
        await delete_file_from_drive(file_id)
    except GoogleHttpError:
        logging.warning(f"Unable to delete file id: {file_id}")


EVENT_TYPES = ["Quiz/Trivia", "Class/Workshop", "Show/Performance", "Ball/Dinner/Gala", "Industry/Career",
               "Party/BBQ/Social", "Sport/Competition", "Trip/Camp", "Cruise", "Other"]


async def agm_allowed(interaction: Interaction) -> bool:
    # event commands only need EVENT, the AGM has always been exec only
    if await user_has_permission(interaction, Permission.EXEC):
        return True
    await interaction.followup.send(embed=error_embed("you need EXEC for the AGM"))
    return False


CULL_WARNING = ("this permanently deletes its receipts, attendance form + responses, photos and Discord event, "
                "and drops transactions that weren't committed.\n\n**you won't be able to apply for Arc's activity "
                "or asset grants for it after** and receipt exports won't include its receipts")


async def cull_problem(guild_id: int, society: SocietyConfig, event_id: str, committing: bool = False) -> str | None:
    """why the event cant be culled yet. committing means its culled right after commit so its claims are in the books"""
    if event_id in society.activity_grants:
        return f"an Arc grant uses this event, run `/grant withdraw_activity {event_id}` first"
    if any(t in society.asset_grants for t in society.event_transactions.get(event_id, [])):
        return "an Arc grant uses a receipt from this event, run `/grant withdraw_asset` first"
    # paid claim is recorded against the event, culling it would make these unpayable
    if open_claims := [c for c in await database.claims.list(guild_id, OPEN_CLAIMS) if c.event_id == event_id]:
        return "pay, reject or delete these claims first:\n" + "\n".join(
            f"- `{c.id}`, ${c.amount:.2f}" for c in open_claims)[:3900]
    if committing:
        return None
    # money already moved so its record has to stay. transaction_id None is a payment cut off mid write
    on_event = society.event_transactions.get(event_id, [])
    if erased := [c for c in await database.claims.list(guild_id, ["REIMBURSED"]) if c.event_id == event_id
                  and (c.transaction_id is None or (c.transaction_id in on_event and not society.in_books(c.transaction_id)))]:
        return (f"culling would wipe these reimbursed claims from the books, run `/event commit {event_id}` first:\n"
                + "\n".join(f"- `{c.id}`, ${c.amount:.2f}" for c in erased)[:3800])
    return None


async def cull(guild: Guild, event_id: str) -> bool:
    """Drops the event and deletes its files, False if it wasn't prepared."""
    society = await database.society.cull_event(guild.id, event_id)
    if society is None:
        return False
    transactions = [society.transactions[t] for t in society.event_transactions[event_id]]
    file_ids = [society.form_id_lookup.get(event_id), *(t.receipt_id for t in transactions),
                *society.event_photos.get(event_id, []), society.event_marketing.get(event_id),
                society.event_risk.get(event_id)]
    await asyncio.gather(*(delete_quietly(f) for f in file_ids if f is not None))
    if discord_event_id := society.discord_event_id_lookup.get(event_id):
        try:
            await (await guild.fetch_scheduled_event(discord_event_id)).delete()
        except HTTPException:  # forbidden too, the cull already happened so forget it anyway
            logging.warning(f"Unable to delete event id: {discord_event_id}")
    await forget_event(guild.id, event_id)
    return True


async def outstanding_requests(guild_id: int, event_id: str) -> list[str]:
    # shortcut: room bookings and print requests have no event id, so they can't be matched until they get one
    content, claims = await asyncio.gather(database.content_requests.list(guild_id, OPEN_CONTENT),
                                           database.claims.list(guild_id, OPEN_CLAIMS))
    return ([f"Content request `{r.id}` ({status_label(r.status)})" for r in content if r.rubric_event_id == event_id]
            + [f"Claim `{c.id}`, ${c.amount:.2f} {c.supplier} ({status_label(c.status)})"
               for c in claims if c.event_id == event_id])


def event_line(society: SocietyConfig, event_id: int, when: datetime) -> str:
    key = str(event_id)
    if key in society.committed_events:
        status = "Committed"
    elif key in society.form_id_lookup:
        status = "Running"
    elif key in society.event_transactions:
        status = "Prepared"
    else:
        status = "Not set up"
    return f"`{event_id}` · {format_dt(when, 'f')} · {status}"


def event_checklist(society: SocietyConfig, event_id: str, has_rubric_banner: bool, outstanding: list[str],
                    has_contact: bool) -> str:
    checks = [(event_id in society.form_id_lookup, "Attendance form (`/event run`)"),
              (bool(society.event_photos.get(event_id)), "Activity photo (button below)"),
              (bool(society.event_marketing.get(event_id)) or has_rubric_banner,
               "Marketing image (button below, or the Rubric banner)"),
              *([(bool(society.event_risk.get(event_id)), "Risk assessment (button below)")]
                if event_id in society.risk_events else []),
              (has_contact, "Your contact details for Arc (`/exec set_details`)"),
              (not outstanding, "No outstanding requests (these block committing)")]
    lines = [progress_bar(sum(ok for ok, _ in checks), len(checks))] + [f"{tick(ok)} {label}" for ok, label in checks]
    return "\n".join(lines + [f"- {o}" for o in outstanding])


# kind: (what it's called, drive folder)
EVENT_FILES = {"photo": ("activity photo", "event_photos"), "marketing": ("marketing image", "event_marketing"),
               "risk": ("risk assessment", "event_risk")}


async def save_event_file(guild_id: int, event_id: str, kind: str, attachment: Attachment) -> Embed:
    name, folder = EVENT_FILES[kind]
    if not grant_file_type(attachment):
        return error_embed(f"{name} {GRANT_FILE_ERROR}")
    file_id = await save_to_drive(attachment, folder)
    if kind == "photo":
        saved, old = await database.society.set_event_photo(guild_id, event_id, file_id)
    else:
        setter = database.society.set_event_marketing if kind == "marketing" else database.society.set_event_risk
        saved, replaced = await setter(guild_id, event_id, file_id)
        old = [replaced] if replaced else []
    if not saved:
        await delete_quietly(file_id)  # event got culled meanwhile, dont leave orphaned files in drive
        return error_embed(prepare_first(event_id))
    await asyncio.gather(*(delete_quietly(f) for f in old))  # new file replaces them
    return success_embed(f"{name} {'replaced' if old else 'saved'} for event {event_id}")


class EventFileForm(Modal):
    def __init__(self, event_id: str, kind: str):
        name = EVENT_FILES[kind][0]
        super().__init__(title=f"Upload {name}")
        self.event_id, self.kind = event_id, kind
        self.file: FileUpload = FileUpload(min_values=1, max_values=1)
        self.add_item(Label(text=name.capitalize(), description="PDF, PNG, JPG or JPEG, replaces the current one",
                            component=self.file))

    async def on_submit(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if await prepared_society(interaction, self.event_id) is None:  # locked events take no new files
            return
        await interaction.followup.send(
            embed=await save_event_file(interaction.guild.id, self.event_id, self.kind, self.file.values[0]),
            ephemeral=True)


class EventFilesView(View):
    """the upload buttons under /event status"""
    def __init__(self, user_id: int, event_id: str, kinds: list[str]):
        super().__init__(timeout=600)
        self.user_id, self.event_id = user_id, event_id
        for kind in kinds:
            button: Button = Button(label=f"Upload {EVENT_FILES[kind][0]}", style=ButtonStyle.secondary)
            button.callback = partial(self.upload, kind)
            self.add_item(button)

    async def upload(self, kind: str, interaction: Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(embed=error_embed("run `/event status` yourself"), ephemeral=True)
            return
        await interaction.response.send_modal(EventFileForm(self.event_id, kind))


class Event(commands.GroupCog, name="event", description="events, from publishing to the ledger",
            group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="publish", description="create an event on Rubric, asks for the details next")
    @app_commands.describe(location="UNSW building or room, or any address",
                           draft="save as a draft instead of publishing (default: True)",
                           event_type="what kind of event (default: Other)",
                           affiliation="who it's run under (default: Arc Clubs)",
                           attendance="how people attend (default: In Person Only)",
                           campus="where it is, unless it's online only (default: On-Campus)",
                           overnight="overnight event? (default: False)",
                           content_request="content request to attach the new event to")
    @app_commands.choices(event_type=[Choice(name=t, value=t) for t in EVENT_TYPES],
                          affiliation=[Choice(name=a, value=a) for a in ("Arc Clubs", "Arc Sport")],
                          attendance=[Choice(name=a, value=a) for a in ("In Person Only", "Online Only", "Hybrid")],
                          campus=[Choice(name=c, value=c) for c in ARC_EVENT_CAMPUS])
    @app_commands.autocomplete(content_request=content_autocomplete, location=location_autocomplete)
    @has_permission(Permission.EXEC)
    @app_commands.guild_only()
    async def publish_event(self, interaction: Interaction, location: app_commands.Range[str, 1, 300], private: bool = False, draft: bool = True,
                            event_type: str = "Other", affiliation: str = "Arc Clubs",
                            attendance: str = "In Person Only", campus: str = "On-Campus", overnight: bool = False,
                            content_request: str | None = None):
        assert interaction.guild is not None
        form = EventForm()
        await form.send(interaction, retry=partial(self.publish_event.callback, self, location=location, private=private, draft=draft, event_type=event_type, affiliation=affiliation, attendance=attendance, campus=campus, overnight=overnight, content_request=content_request))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        assert interaction.guild is not None
        name, description, address = form.name.value.strip(), form.description.value.strip(), location.strip()

        if (rubric := await require_rubric(interaction)) is None:
            form.keep()
            return
        try:
            start_dt, end_dt = parse_local(form.start_at.value), parse_local(form.end_at.value)
        except ValueError as e:
            await form.fail(str(e))
            return
        if end_dt <= start_dt:
            await form.fail("event has to end after it starts")
            return
        expenditure, income = parse_amount(form.expenditure.value), parse_amount(form.income.value)
        if expenditure is None or income is None:
            await form.fail("spend and income have to be dollar amounts")
            return
        try:
            event_id, url = await submit_event(
                rubric.session_id, rubric.society_id, name, description, address, start_dt, end_dt, private, draft,
                event_type, ARC_EVENT_FORM_ID, arc_event_answers(affiliation, attendance, campus, overnight, expenditure, income))
        except RubricMaybeSaved as e:  # NOTE: no retry button, it could make the event twice
            form.keep()
            await interaction.followup.send(embed=error_embed(str(e)), ephemeral=True)
            return
        except (RubricAPIError, KeyError, ValueError) as e:
            await form.fail(f"Rubric rejected the event: {e}")
            return

        await remember_event(interaction.guild.id, name, str(event_id))
        request = content_request and await database.content_requests.set_fields(
            interaction.guild.id, content_request, {"rubric_event_id": str(event_id), "status": "IN_PROGRESS"})
        if request:
            await sync_content_post(self.bot, request, f"{interaction.user.mention} published the Rubric event.")
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "rubric_event", str(event_id), name)
        await interaction.followup.send(embed=success_embed(
            f"{'drafted' if draft else 'published'} **{name}** (ID `{event_id}`)" + (f"\n{url}" if url else "")
            + f"\nrun `/event prepare {event_id}` to start its accounting"
            + (f"\ncontent request `{content_request}` not found and wasn't linked" if content_request and not request else "")))

    @app_commands.command(name="prepare",
                        description="set up an event for accounting"
                        " and optionally make a discord event")
    @app_commands.describe(event_id="event ID to prepare",
                           create_discord_event="make a discord event (default: False)",
                           agm="mark as the AGM (needs EXEC, preparing again resets it, default: False)",
                           offsite="it's off campus (needs a risk assessment)",
                           overnight="it runs overnight (needs a risk assessment)",
                           alcohol="there's alcohol (needs a risk assessment)",
                           risk_assessment="override whether it needs a risk assessment")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: EventIdInput, create_discord_event: bool = False,
                            agm: bool = False, offsite: bool = False, overnight: bool = False, alcohol: bool = False,
                            risk_assessment: bool | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if (rubric := await require_rubric(interaction)) is None:
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(event_id_problem(e)))
            return
        if str(event.society_id) != rubric.society_id:
            await interaction.followup.send(embed=error_embed(">:( not your event"))
            return

        end = event.event_end_time or event.event_start_time
        if now() > end + GRANT_WINDOW:
            await interaction.followup.send(embed=error_embed(
                f"event {event_id} ended {fmt_dt(end)}, over 30 days ago. Arc won't take an activity grant "
                "for it and it can't be prepared"))
            return

        current = await database.society.get_settings(interaction.guild.id)
        was_agm = current is not None and event_id in current.agm_events
        if (agm or was_agm) and not await agm_allowed(interaction):  # marking and unmarking the AGM is exec only
            return

        started = event.event_start_time < now()
        discord_event_id = None
        if create_discord_event:
            # only discord needs these, accounting can be set up for an event any time
            if started:
                await interaction.followup.send(embed=error_embed(
                    "event already started. Discord can't schedule it now, run this again without `create_discord_event`"))
                return
            if event.event_end_time is None:
                await interaction.followup.send(embed=error_embed("event has no end time"))
                return
            if event.event_end_time.year - event.event_start_time.year > 5:
                await interaction.followup.send(embed=error_embed("event can't be longer than 5 years"))
                return

            discord_event = await interaction.guild.create_scheduled_event(
                name=event.event_name[:100],
                description=(
                    event.event_description[:997] + "..."
                    if len(event.event_description) > 1000 else event.event_description),
                start_time=event.event_start_time,
                end_time=event.event_end_time,
                entity_type=EntityType.external,
                location=event.event_address[:100],
                privacy_level=PrivacyLevel.guild_only
            )
            discord_event_id = discord_event.id
        
        if not create_discord_event and current:
            discord_event_id = current.discord_event_id_lookup.get(event_id)  # keep the scheduled event unless replacing it

        society = await database.society.prepare_event(interaction.guild.id, event_id, discord_event_id)
        await database.society.set_agm(interaction.guild.id, event_id, agm)
        needs_risk = risk_assessment if risk_assessment is not None else offsite or overnight or alcohol
        await database.society.set_risk_needed(interaction.guild.id, event_id, needs_risk)
        await database.society.set_event_end(interaction.guild.id, event_id, end.astimezone(timezone.utc))
        try:
            old_discord_event_id = society.discord_event_id_lookup.get(event_id)
            if old_discord_event_id is not None and old_discord_event_id != discord_event_id:
                old_discord_event = await interaction.guild.fetch_scheduled_event(old_discord_event_id)
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Couldn't delete discord event for event {event_id}.")
        
        await remember_event(interaction.guild.id, event.event_name, event_id)

        await interaction.followup.send(embed=success_embed(
            "event prepared" + (", it's the AGM" if agm else "")
            + (f"\nit needs a risk assessment, attach it from `/event status {event_id}`" if needs_risk else "")))

    @app_commands.command(name="run", description="make an event's attendance form, QR code and check-in button")
    @app_commands.describe(event_id="event ID to run",
                           replace="replace the existing form (default: False)",
                           checkin="post a check-in button here too (default: True)")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: EventIdInput, replace: bool = False,
                        checkin: bool = True):
        assert interaction.guild is not None
        await interaction.response.defer()

        if (rubric := await require_rubric(interaction)) is None:
            return

        if (society := await prepared_society(interaction, event_id)) is None:
            return
        if event_id in society.agm_events and not await agm_allowed(interaction):
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(event_id_problem(e)))
            return

        default_form_id = society.default_form_id
        new_form = replace or event_id not in society.form_id_lookup
        if default_form_id is None and new_form:
            await interaction.followup.send(embed=error_embed("run `/attendance form set_default` first"))
            return

        form_id: str
        if default_form_id is not None and new_form:
            form_id = await create_default_google_form(
                event.event_name, default_form_id, society.form_editors)
        else:
            form_id = society.form_id_lookup[event_id]
            await set_form_published(form_id, True)  # may have been closed by finish_event

        try:
            if event_id in society.form_id_lookup and replace:
                await delete_file_from_drive(society.form_id_lookup[event_id])
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete old form id: {society.form_id_lookup[event_id]}")

        form_link = await generate_form_link(form_id)
        await database.society.set_form_id_for_event(interaction.guild.id, event_id, form_id, reset_checkins=replace)

        risk = (f"\nno risk assessment yet, attach it from `/event status {event_id}`"
                if event_id in society.risk_events and not society.event_risk.get(event_id) else "")
        await interaction.followup.send(file=await asyncio.to_thread(qrcode_file, form_link),
                    embed=success_embed(f"[form link]({form_link}) and QR code ready" + risk))
        if checkin and (problem := await post_checkin(interaction, event_id, event.event_name[:200])):
            await interaction.followup.send(embed=error_embed(problem), ephemeral=True)

    @app_commands.command(name="finish", description="close the event's form to everyone")
    @app_commands.describe(event_id="event ID to finish")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def finish_event(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer()

        society = await database.society.get_settings(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed(
                f"no form for this event, run `/event run {event_id}` first"))
            return

        await set_form_published(society.form_id_lookup[event_id], False)
        # closes its check in buttons, /event run reopens the form and posts a new one
        await database.society.remove_attendance_messages(
            interaction.guild.id, [m for m, key in society.attendance_messages.items() if key == event_id])
        await interaction.followup.send(embed=success_embed(
            "form closed, responses are kept. `/event run` reopens it"))

    @app_commands.command(name="commit",
                        description="commit an event (copies its transactions to the ledger)"
                        " (unless false) and gives a summary")
    @app_commands.describe(event_id="event ID to commit",
                           push_to_ledger="push to the ledger (default: True)",
                           grant_category="activity grant category (submits Arc's activity grant once per event)",
                           joint_with="other clubs or programs that ran this with you",
                           attendance_fees="what attendees paid, if anything (default: worked out from income)",
                           sync_tickets="pull in Rubric ticket sales first (default: True)")
    @app_commands.choices(grant_category=[app_commands.Choice(name=c, value=c) for c in GRANT_CATEGORIES])
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def commit_event(self, interaction: Interaction, event_id: EventIdInput, push_to_ledger: bool = True,
                           grant_category: str | None = None,
                           joint_with: app_commands.Range[str, 1, 500] | None = None,
                           attendance_fees: app_commands.Range[str, 1, 500] | None = None, sync_tickets: bool = True):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        if not push_to_ledger and (grant_category or joint_with or attendance_fees):
            await interaction.followup.send(embed=error_embed(
                "activity grant only gets submitted when pushing to the ledger, leave out `push_to_ledger:False`"))
            return

        if (society := await prepared_society(interaction, event_id, allow_stale=True)) is None:
            return

        stale = society.is_stale(event_id)
        if stale:
            # past arc's deadline, record what it has and cull it, nothing else
            if not push_to_ledger or grant_category or joint_with or attendance_fees:
                await interaction.followup.send(embed=error_embed(
                    f"{stale_event(event_id)}\nit can only be committed to the ledger, no grant"))
                return
            if (problem := await cull_problem(interaction.guild.id, society, event_id, committing=True)) is not None:
                await interaction.followup.send(embed=error_embed(problem))
                return
            view = ConfirmView(interaction.user.id, "Commit and cull")
            await interaction.followup.send(embed=error_embed(
                f"event {event_id} is past its activity grant deadline. it gets culled once its transactions "
                f"go to the ledger. {CULL_WARNING}"), view=view)
            await view.wait()
            if not view.confirmed:
                await interaction.followup.send(embed=success_embed("cancelled, nothing committed"))
                return
        elif event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("no attendance form yet\n"
                "run `/event run <event_id>` to make one"))
            return

        if push_to_ledger and not stale and (outstanding := await outstanding_requests(interaction.guild.id, event_id)):
            await interaction.followup.send(embed=error_embed(
                "finish these before committing:\n" + "\n".join(f"- {o}" for o in outstanding)[:3900]))
            return

        # missing ticket income would go to the ledger and grant, so a failed sync stops the commit
        if sync_tickets and (rubric := await database.rubrics.get_by_id(interaction.guild.id)) is not None:
            try:
                _, _, err = await sync_ticket_income(interaction.guild.id, society, rubric, event_id)
            except (*RUBRIC_ERRORS, KeyError, ValueError):
                err = "couldn't get tickets from Rubric for this event"
            if err is not None:
                await interaction.followup.send(embed=error_embed(
                    f"{err}\nnothing committed. try again, or use `sync_tickets:False` if this event has no tickets"))
                return
            society = await database.society.get_by_id(interaction.guild.id)
            assert society is not None

        transactions = [
            society.transactions[transaction_id]
                for transaction_id in society.event_transactions[event_id]
        ]            
        
        receipt_ids = society.receipts_lookup.get(event_id, [])
        records, transactions_spreadsheet, receipt_files, members = await asyncio.gather(
            attendance_records(interaction.guild.id, society, event_id),
            export_income_and_expenditure_spreadsheet(
                transactions,
                f"{interaction.guild.name} (Event {event_id})",
                society.financial_year_end,
                society.financial_year),
            asyncio.gather(*(download_file_from_drive(file_id) for file_id in receipt_ids)),
            verified_zids(interaction.guild.id))
        attendance_spreadsheet = await responses_to_excel(records)

        summary_embed = Embed(
            title="Event summary",
            color=Color.blurple(),
            description=f"{len(transactions)} transactions "
            + ("**not** " if not push_to_ledger else "") + "pushed to the ledger"
        )
        zids, invalid_zids = parse_zids(records)
        summary_embed.add_field(
            name="Attendance",
            value=f"{len(records)} responses"
            f"\n{len(zids)} unique valid zIDs"
            f"\n{len(zids & members)} verified members"
            + (f"\n{invalid_zids} missing/invalid zIDs" if invalid_zids else ""),
            inline=False)
        if owings := calculate_owings(transactions):
            summary_embed.add_field(
                name="Owing",
                value="\n".join(owing_line(p, a) for p, a in owings.items())[:1024],
                inline=False)
        
        spreadsheets = [
            File(attendance_spreadsheet, "Attendance Spreadsheet.xlsx"),
            File(transactions_spreadsheet, "Transactions Spreadsheet.xlsx"),
        ]
        
        if push_to_ledger:
            await database.society.commit_events_to_ledger(interaction.guild.id, event_id)
            await database.society.mark_event_committed(interaction.guild.id, event_id)
            if stale:
                await cull(interaction.guild, event_id)
                summary_embed.add_field(name="Culled", inline=False,
                                        value="the event was past the activity grant deadline and got culled after committing")
            else:
                grant = await self._apply_for_grant(
                    interaction, society, event_id, grant_category, joint_with, attendance_fees,
                    arc_members=len(zids), attendees=len(records), transactions=transactions,
                    attendance=attendance_spreadsheet.getvalue(), breakdown=transactions_spreadsheet.getvalue(),
                    receipts=[(society.receipt_transaction_lookup.get(rid), f.getvalue(), name)
                              for rid, (f, name) in zip(receipt_ids, receipt_files, strict=True)])
                summary_embed.add_field(name="Activity grant", value=grant, inline=False)

        await interaction.followup.send(
            embed=summary_embed,
            files=spreadsheets,
        )
                
        for receipt_id, (receipt_file, file_name) in zip(receipt_ids, receipt_files, strict=True):
            transaction_id = society.receipt_transaction_lookup.get(receipt_id)
            if transaction_id is None:
                logging.warning("Transaction id for receipt not found, skipping...")
                continue
            
            transaction = society.transactions.get(transaction_id)
            if transaction is None:
                # if somehow that happens
                logging.warning("Transaction not found, skipping...")
                continue
            
            receipt_embed = Embed(
                title=f"Receipt {file_name} (ID: {receipt_id})",
                color=Color.blurple(),
                description=transaction.description
            )
            
            await interaction.followup.send(
                embed=receipt_embed,
                file=File(receipt_file, file_name),
                ephemeral=True
            )

    async def _apply_for_grant(self, interaction: Interaction, society: SocietyConfig, event_id: str,
                               category: str | None, joint_with: str | None,
                               fees: str | None, *, arc_members: int, attendees: int, transactions: list,
                               attendance: bytes, breakdown: bytes,
                               receipts: list[tuple[str | None, bytes, str]]) -> str:
        assert interaction.guild is not None
        gid = interaction.guild.id
        existing = society.activity_grants.get(event_id)
        if existing is not None:
            return f"already applied ({GRANT_STAGES[existing.status]}), Arc only takes one grant per event"
        if not category:
            return "not applied, re-run this with `grant_category` to submit Arc's activity grant"
        stored = society.event_photos.get(event_id, [])
        if not stored:
            return "not applied, Arc needs a photo. upload one from `/event status` then re-run this"
        rubric = await database.rubrics.get_by_id(gid)
        if rubric is None:
            return "not applied, run `/rubric setup` first"
        contact = await database.exec_details.get_by_id(interaction.user.id)
        if contact is None:
            return "not applied, Arc needs your contact details, save them with `/exec set_details`"
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (*RUBRIC_ERRORS, ValueError):
            return "not applied, couldn't load the event from Rubric"
        if event.event_end_time is None:
            return "not applied, the Rubric event has no end time"
        try:
            stored_photo = await stored_grant_file(stored)
        except GoogleHttpError:
            return "not applied, couldn't load the photo from Google Drive, try again"
        if stored_photo is None:
            return ("not applied, none of the uploaded photos are a PDF, PNG, JPG or JPEG. "
                    "upload one from `/event status` then re-run this")
        if bad := [name for _, _, name in receipts if grant_file_name(name) is None]:  # e.g. heic pil cant convert
            return f"not applied, receipt {', '.join(bad)} {GRANT_FILE_ERROR}, replace it then re-run this"
        if not await database.society.claim_grant(gid, "activity_grants", event_id, interaction.user.id):
            return "already applied, Arc only takes one grant per event"

        expenses = [t for t in transactions if t.type == "DR"]
        income = sum((abs(t.amount) for t in transactions if t.type == "CR"), Decimal("0"))
        try:
            photo_url = await upload_file(*stored_photo)

            # uploaded marketing image, else rubric event banner, else the photo
            marketing_url = event.logo_url or photo_url
            if (marketing_id := society.event_marketing.get(event_id)) and (found := await stored_grant_file([marketing_id])):
                marketing_url = await upload_file(*found)  # one arc wont take falls back to the banner or photo
            attendance_url, breakdown_url, *receipt_urls = await asyncio.gather(
                upload_file(attendance, "Attendance.xlsx"), upload_file(breakdown, "Income and expenditure.xlsx"),
                *(upload_file(data, grant_file_name(name) or name) for _, data, name in receipts))
            descriptions = [society.transactions[tid].description if tid in society.transactions else name
                            for tid, _, name in receipts]
            url_by_transaction = {tid: url for (tid, _, _), url in zip(receipts, receipt_urls) if tid}
            evidence = GrantEvidence(
                event_id=event.event_id, event_name=event.event_name, event_start=event.event_start_time,
                event_end=event.event_end_time, description=event.event_description, category=category,
                contact_name=contact.full_name, contact_email=contact.email, arc_members=arc_members,
                attendees=attendees, attendance_fees=fees or ("Free" if income == 0 else "See the income breakdown"),
                attendance_url=attendance_url, photo_url=photo_url,
                expenditure=sum((abs(t.amount) for t in expenses), Decimal("0")),
                expenditure_gst=sum((non_alcohol_gst(t) for t in expenses), Decimal("0")), income=Decimal(income),
                breakdown_url=breakdown_url, marketing_url=marketing_url,
                receipts=list(zip(descriptions, receipt_urls)), joint_with=joint_with,
                alcohol=sum((t.alcohol_amount for t in expenses), Decimal("0")),
                overseas=[(t.description, t.foreign_amount, abs(t.amount), url_by_transaction.get(t.id))
                          for t in expenses if t.foreign_amount])
            uuid = await submit_form(rubric.session_id, rubric.society_id, ACTIVITY_GRANT_FORM_ID,
                                     activity_grant_answers(evidence))
        except RubricMaybeSaved as e:  # NOTE: keep the claim, clearing it would let it go to arc twice
            # submitted_at marks it as lost so withdraw can free it
            await database.society.set_grant(gid, "activity_grants", event_id, GrantSubmission(
                submitted_at=now(), submitted_by=interaction.user.id))
            return f"{e} if it isn't there, run `/grant withdraw_activity` then try again"
        except Exception as e:
            await database.society.set_grant(gid, "activity_grants", event_id, None)  # or it stays "submitting" forever
            if not isinstance(e, (*RUBRIC_ERRORS, GoogleHttpError)):
                raise
            return f"not submitted: {e}. fix it and re-run this"

        await database.society.set_grant(gid, "activity_grants", event_id, GrantSubmission(
            uuid=uuid, status="submitted", submitted_at=now(),
            submitted_by=interaction.user.id))
        # stop the exec queue nagging about this event's grant
        for request in await database.content_requests.list(gid):
            if request.rubric_event_id == event_id and not request.activity_grant_submitted:
                await database.content_requests.set_fields(gid, request.id, {"activity_grant_submitted": True})
        return f"submitted to Arc (`{uuid}`), check on it with `/event status {event_id}`"



    @app_commands.command(name="status", description="what an event still needs: form, photos, outstanding requests, activity grant")
    @app_commands.describe(event_id="event to check")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def status(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        if (society := await prepared_society(interaction, event_id, allow_stale=True)) is None:
            return
        rubric = await database.rubrics.get_by_id(gid)
        grants = await refresh_grants(gid, "activity_grants", society.activity_grants, rubric)

        event = None
        if rubric is not None:
            try:
                event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
            except (*RUBRIC_ERRORS, ValueError):
                pass  # checklist below doesnt need rubric
        blockers = await outstanding_requests(gid, event_id)
        has_contact = await database.exec_details.get_by_id(interaction.user.id) is not None
        grant = grants.get(event_id)
        stage = event_stage(event.event_start_time if event else None, event.event_end_time if event else None,
                            now(), event_id in society.committed_events, grant)
        deadline = society.grant_deadline(event_id)
        lock = ("" if deadline is None or event_id in society.committed_events
                else f"\n{stale_event(event_id)}" if society.is_stale(event_id)
                else f"\nactivity grant deadline {fmt_dt(deadline)}, locked after that")
        description = (stage + (f"\nGrant `{grant.uuid}`" if grant and grant.uuid else "") + lock + "\n"
                       + event_checklist(society, event_id, bool(event and event.logo_url), blockers, has_contact))
        embed = Embed(title=f"{event.event_name if event else 'Event'} `{event_id}`", description=description[:4096],
                      color=Color.blue())
        if event_id in society.committed_events or society.is_stale(event_id):
            await interaction.followup.send(embed=embed)  # nothing left to upload to
            return
        kinds = ["photo", "marketing"] + (["risk"] if event_id in society.risk_events else [])
        await interaction.followup.send(embed=embed, view=EventFilesView(interaction.user.id, event_id, kinds))

    @app_commands.command(name="list_events",
                        description="list events, or the dates of one recurring event")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    @app_commands.describe(recurring_event_id="ID of a recurring event")
    async def list_events(self, interaction: Interaction, recurring_event_id: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if (rubric := await require_rubric(interaction)) is None:
            return

        society = await database.society.get_settings(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if recurring_event_id is None:
            try:
                events = await fetch_events(rubric.session_id, rubric.society_id)
            except RubricAPIError as e:
                await interaction.followup.send(embed=error_embed(str(e)))
                return

            series = [e for e in events if e.is_recurring]
            # one series failing shouldnt lose the whole list
            dates = await asyncio.gather(*(fetch_recurring_event_details(rubric.session_id, rubric.society_id, e.event_id)
                                           for e in series), return_exceptions=True)
            series_dates = dict(zip((e.event_id for e in series), dates, strict=True))

            async def page_generator() -> PageGenerator:
                for event in events:
                    if not event.is_recurring:
                        link = f"\n[Rubric event]({event.purchase_url})" if event.purchase_url else ""
                        yield Page(name=f"{event.event_name[:100]}",
                                   value=event_line(society, event.event_id, event.event_time) + link)
                        continue
                    occurrences = series_dates[event.event_id]
                    if isinstance(occurrences, BaseException):
                        logging.warning(f"Couldn't load recurring event {event.event_id}: {occurrences!r}")
                        lines = ["couldn't load its dates, try `/event list_events` with this ID"]
                    else:
                        ordered = sorted(occurrences, key=lambda o: o.event_start_time)
                        lines = [event_line(society, o.event_id, o.event_start_time) for o in ordered] or ["no dates yet"]
                    count = "" if isinstance(occurrences, BaseException) else f" · {len(occurrences)} dates"
                    for i, value in enumerate(chunk_lines(lines, SERIES_FIELD_LIMIT)):
                        yield Page(name=f"{event.event_name[:100]} (ID: {event.event_id}){count}" + (" (cont.)" if i else ""),
                                   value=value)
            view = await PaginationView.create(
                interaction, page_generator(), title="Events", items_per_page=EVENTS_PER_PAGE,
                description="use the ID in `code` with commands like `/event prepare`")
            await view.wait()
        else:
            if not recurring_event_id.isdigit():
                await interaction.followup.send(embed=error_embed("that's not a valid recurring event ID"))
                return
            try:
                recurring_events = await fetch_recurring_event_details(
                    rubric.session_id, rubric.society_id, int(recurring_event_id))
            except RubricAPIError as e:
                await interaction.followup.send(embed=error_embed(str(e)))
                return

            async def page_generator() -> PageGenerator:
                for event in sorted(recurring_events, key=lambda o: o.event_start_time):
                    yield Page(name=event.event_name[:100], value=event_line(society, event.event_id, event.event_start_time))
            view = await PaginationView.create(
                interaction, page_generator(),
                title=f"Dates of recurring event {recurring_event_id}", description="every date in this series")
            await view.wait()

    @app_commands.command(name="cull",
                        description="cull an event: removes non-ledger transactions, receipts, photos and the form")
    @app_commands.describe(event_id="event ID to cull")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def cull_event(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        current = await database.society.get_by_id(interaction.guild.id)
        if current is None or event_id not in current.event_transactions:
            await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
            return
        if (problem := await cull_problem(interaction.guild.id, current, event_id)) is not None:
            await interaction.followup.send(embed=error_embed(problem))
            return
        view = ConfirmView(interaction.user.id, "Cull")
        await interaction.followup.send(embed=error_embed(
            f"cull event {event_id}? {CULL_WARNING}"), view=view)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=success_embed("cull cancelled, nothing deleted"))
            return

        if not await cull(interaction.guild, event_id):
            await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
            return

        await interaction.followup.send(embed=success_embed("event culled"))

    @app_commands.command(name="archive", description="archive a Rubric event")
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    @app_commands.guild_only()
    async def archive_event_(self, interaction: Interaction, event_id: EventIdInput):
        await interaction.response.defer(ephemeral=True)
        if (rubric := await require_rubric(interaction)) is None:
            return
        try:
            await archive_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError) as e:
            await interaction.followup.send(embed=error_embed(f"couldn't archive: {e}"))
            return
        await interaction.followup.send(embed=success_embed(f"archived event {event_id}"))

    @app_commands.command(name="get_attendance_spreadsheet",
                        description="get the attendance spreadsheet for an event")
    @app_commands.describe(event_id="event ID to get the spreadsheet for")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def get_attendance_spreadsheet(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_settings(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("run `/event prepare <event_id>` first, then"
                                  " `/event run <event_id>` (if you already ran `prepare`)"))
            return

        if event_id not in society.agm_events:
            attendance_file = await responses_to_excel(
                await attendance_records(interaction.guild.id, society, event_id))
            await interaction.followup.send(
                embed=success_embed(f"attendance spreadsheet for event {event_id}"),
                file=File(attendance_file, "Attendance Spreadsheet.xlsx")
            )
            return

        if not await agm_allowed(interaction):
            return
        records, members = await asyncio.gather(
            attendance_records(interaction.guild.id, society, event_id), verified_zids(interaction.guild.id))
        for record in records:
            zids, _ = parse_zids([record])
            record["Verified member"] = "Yes" if zids & members else "No"

        verified_count = sum(record["Verified member"] == "Yes" for record in records)
        await interaction.followup.send(
            embed=success_embed(f"AGM attendance: {len(records)} responses, {verified_count} verified members"),
            file=File(await responses_to_excel(records), "AGM Attendance.xlsx"))


async def post_checkin(interaction: Interaction, event_id: str, title: str) -> str:
    """posts the check-in button where /event run was used, returns why it couldn't"""
    assert interaction.guild is not None
    if await database.verify.get_settings(interaction.guild.id) is None:
        return "no check-in button, set up verification first (`/verify setup`)"
    if not isinstance(interaction.channel, Messageable):
        return "no check-in button, can't send messages in this channel"
    message = await interaction.channel.send(embed=Embed(
        title=f"Check in: {title}",
        description="press the button to check in (your verified details go to the attendance form)"
                    "\nnot verified yet? run `/verify unsw_email` first",
        color=Color.blurple()), view=CheckInView())
    await database.society.set_attendance_message(interaction.guild.id, message.id, event_id)
    return ""


async def setup(bot: commands.Bot):
    await bot.add_cog(Event(bot))
