from functools import partial
from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Attachment, Interaction, EntityType, PrivacyLevel, File, Guild, NotFound, HTTPException, Embed, Color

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
GRANT_FILE_ERROR = "has to be a PDF, PNG, JPG or JPEG."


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
    await interaction.followup.send(embed=error_embed("You need the EXEC permission for the AGM."))
    return False


CULL_WARNING = ("This permanently deletes its receipts, attendance form and responses, photos and Discord event, "
                "and drops transactions that weren't committed.\n\n**You won't be able to apply for Arc's activity "
                "or asset grants for it afterwards**, and receipt exports won't include its receipts. This can't be undone.")


async def cull_problem(guild_id: int, society: SocietyConfig, event_id: str, committing: bool = False) -> str | None:
    """why the event cant be culled yet. committing means its culled right after commit so its claims are in the books"""
    if event_id in society.activity_grants:
        return f"An Arc grant uses this event. Run `/grant withdraw_activity {event_id}` first."
    if any(t in society.asset_grants for t in society.event_transactions.get(event_id, [])):
        return "An Arc grant uses a receipt from this event. Run `/grant withdraw_asset` first."
    # paid claim is recorded against the event, culling it would make these unpayable
    if open_claims := [c for c in await database.claims.list(guild_id, OPEN_CLAIMS) if c.event_id == event_id]:
        return "Pay, reject or delete these claims first:\n" + "\n".join(
            f"- `{c.id}`, ${c.amount:.2f}" for c in open_claims)[:3900]
    if committing:
        return None
    # money already moved so its record has to stay. transaction_id None is a payment cut off mid write
    on_event = society.event_transactions.get(event_id, [])
    if erased := [c for c in await database.claims.list(guild_id, ["REIMBURSED"]) if c.event_id == event_id
                  and (c.transaction_id is None or (c.transaction_id in on_event and not society.in_books(c.transaction_id)))]:
        return (f"Culling would erase these reimbursed claims from the books, run `/event commit {event_id}` first:\n"
                + "\n".join(f"- `{c.id}`, ${c.amount:.2f}" for c in erased)[:3800])
    return None


async def cull(guild: Guild, event_id: str) -> bool:
    """Drops the event and deletes its files, False if it wasn't prepared."""
    society = await database.society.cull_event(guild.id, event_id)
    if society is None:
        return False
    transactions = [society.transactions[t] for t in society.event_transactions[event_id]]
    file_ids = [society.form_id_lookup.get(event_id), *(t.receipt_id for t in transactions),
                *society.event_photos.get(event_id, []), society.event_marketing.get(event_id)]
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
              (bool(society.event_photos.get(event_id)), "Activity photo (`/event upload_activity_photo`)"),
              (bool(society.event_marketing.get(event_id)) or has_rubric_banner,
               "Marketing image (`/event upload_marketing_photo`, or the Rubric banner)"),
              (has_contact, "Your contact details for Arc (`/exec set_details`)"),
              (not outstanding, "No outstanding requests (these block committing)")]
    lines = [progress_bar(sum(ok for ok, _ in checks), len(checks))] + [f"{tick(ok)} {label}" for ok, label in checks]
    return "\n".join(lines + [f"- {o}" for o in outstanding])


class Event(commands.GroupCog, name="event", description="An event from publishing to the ledger",
            group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="publish", description="Create an event on Rubric, the details are asked for next.")
    @app_commands.describe(location="UNSW building or room, or type any address",
                           draft="Save as a draft instead of publishing (Default: True)",
                           event_type="What kind of event it is (Default: Other)",
                           affiliation="Who it's run under (Default: Arc Clubs)",
                           attendance="How people attend (Default: In Person Only)",
                           campus="Where it is, unless it's online only (Default: On-Campus)",
                           overnight="Is it an overnight event? (Default: False)",
                           content_request="Content request to attach the new event to")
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
            await form.fail("The event must end after it starts.")
            return
        expenditure, income = parse_amount(form.expenditure.value), parse_amount(form.income.value)
        if expenditure is None or income is None:
            await form.fail("Expenditure and income have to be dollar amounts.")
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
            await form.fail(f"Rubric refused the event: {e}")
            return

        await remember_event(interaction.guild.id, name, str(event_id))
        request = content_request and await database.content_requests.set_fields(
            interaction.guild.id, content_request, {"rubric_event_id": str(event_id), "status": "IN_PROGRESS"})
        if request:
            await sync_content_post(self.bot, request, f"{interaction.user.mention} published the Rubric event.")
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "rubric_event", str(event_id), name)
        await interaction.followup.send(embed=success_embed(
            f"{'Drafted' if draft else 'Published'} **{name}** (ID {event_id})." + (f"\n{url}" if url else "")
            + f"\nRun `/event prepare {event_id}` to start its accounting."
            + (f"\nContent request `{content_request}` wasn't found, so it wasn't linked." if content_request and not request else "")))

    @app_commands.command(name="prepare",
                        description="Prepares event by setting up event for accounting"
                        " and creating discord event.")
    @app_commands.describe(event_id="Event ID to prepare.",
                           create_discord_event="Create discord event (Default: False).",
                           agm="Mark this event as the AGM, needs EXEC. Preparing again sets it again (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: EventIdInput, create_discord_event: bool = False,
                            agm: bool = False):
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
            await interaction.followup.send(embed=error_embed("You're not the owner of this event!"))
            return

        end = event.event_end_time or event.event_start_time
        if now() > end + GRANT_WINDOW:
            await interaction.followup.send(embed=error_embed(
                f"Event {event_id} ended {fmt_dt(end)}, more than 30 days ago, so Arc won't take an activity grant "
                "for it and it can't be prepared."))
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
                    "Event has already started, so Discord can't schedule it. Run this again without `create_discord_event`."))
                return
            if event.event_end_time is None:
                await interaction.followup.send(embed=error_embed("Event has no end time."))
                return
            if event.event_end_time.year - event.event_start_time.year > 5:
                await interaction.followup.send(embed=error_embed("Event cannot be more than 5 years long."))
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
        await database.society.set_event_end(interaction.guild.id, event_id, end.astimezone(timezone.utc))
        try:
            old_discord_event_id = society.discord_event_id_lookup.get(event_id)
            if old_discord_event_id is not None and old_discord_event_id != discord_event_id:
                old_discord_event = await interaction.guild.fetch_scheduled_event(old_discord_event_id)
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Couldn't delete discord event for event {event_id}.")
        
        await remember_event(interaction.guild.id, event.event_name, event_id)

        await interaction.followup.send(embed=success_embed("Event has been prepared." + (" It's the AGM." if agm else "")))

    @app_commands.command(name="run", description="Create an event's attendance form and QR code.")
    @app_commands.describe(event_id="Event ID to run.",
                           replace="Replace existing form (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: EventIdInput, replace: bool = False):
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
            await interaction.followup.send(embed=error_embed("You need to run `/attendance form set_default` first"))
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

        await interaction.followup.send(file=await asyncio.to_thread(qrcode_file, form_link),
                    embed=success_embed(f"[Form Link]({form_link}) and QR code have been generated."))

    @app_commands.command(name="finish", description="Close the event's form so it can't be viewed.")
    @app_commands.describe(event_id="Event ID to finish.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def finish_event(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer()

        society = await database.society.get_settings(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(embed=error_embed(
                f"No form for this event, run `/event run {event_id}` first"))
            return

        await set_form_published(society.form_id_lookup[event_id], False)
        # closes its check in buttons, reopening w/ /event run needs a new /event post_checkin
        await database.society.remove_attendance_messages(
            interaction.guild.id, [m for m, key in society.attendance_messages.items() if key == event_id])
        await interaction.followup.send(embed=success_embed(
            "Form closed. Responses are kept, run `/event run` to reopen it."))

    @app_commands.command(name="commit",
                        description="Commit event, copies all transactions to ledger"
                        " (unless false) and returns event summary.")
    @app_commands.describe(event_id="Event ID to commit.",
                           push_to_ledger="Push to ledger (Default: True)",
                           grant_category="Activity grant category, this submits Arc's activity grant (once per event)",
                           joint_with="Other clubs or programs that ran this with you",
                           attendance_fees="What attendees paid, if anything (default: worked out from income)",
                           sync_tickets="Pull in Rubric ticket sales first (Default: True)")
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
                "The activity grant is only submitted when pushing to the ledger, leave out `push_to_ledger:False`."))
            return

        if (society := await prepared_society(interaction, event_id, allow_stale=True)) is None:
            return

        stale = society.is_stale(event_id)
        if stale:
            # past arc's deadline, record what it has and cull it, nothing else
            if not push_to_ledger or grant_category or joint_with or attendance_fees:
                await interaction.followup.send(embed=error_embed(
                    f"{stale_event(event_id)}\nIt can only be committed to the ledger, without a grant."))
                return
            if (problem := await cull_problem(interaction.guild.id, society, event_id, committing=True)) is not None:
                await interaction.followup.send(embed=error_embed(problem))
                return
            view = ConfirmView(interaction.user.id, "Commit and cull")
            await interaction.followup.send(embed=error_embed(
                f"Event {event_id} is past its activity grant deadline, so after its transactions go to the ledger "
                f"it's culled. {CULL_WARNING}"), view=view)
            await view.wait()
            if not view.confirmed:
                await interaction.followup.send(embed=success_embed("Cancelled, nothing was committed."))
                return
        elif event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("No attendance form detected.\n"
                "You need to run `/event run <event_id>` to generate attendance"))
            return

        if push_to_ledger and not stale and (outstanding := await outstanding_requests(interaction.guild.id, event_id)):
            await interaction.followup.send(embed=error_embed(
                "Finish these before committing:\n" + "\n".join(f"- {o}" for o in outstanding)[:3900]))
            return

        # missing ticket income would go to the ledger and grant, so a failed sync stops the commit
        if sync_tickets and (rubric := await database.rubrics.get_by_id(interaction.guild.id)) is not None:
            try:
                _, _, err = await sync_ticket_income(interaction.guild.id, society, rubric, event_id)
            except (*RUBRIC_ERRORS, KeyError, ValueError):
                err = "Couldn't fetch tickets from Rubric for this event."
            if err is not None:
                await interaction.followup.send(embed=error_embed(
                    f"{err}\nNothing was committed. Try again, or use `sync_tickets:False` if this event has no tickets."))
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
            title="Event Summary",
            color=Color.blurple(),
            description=f"{len(transactions)} Transactions have "
            + ("**not** " if not push_to_ledger else "") + "been pushed to ledger."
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
                                        value="Past the activity grant deadline, so the event was culled after committing.")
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
            return f"Already applied ({GRANT_STAGES[existing.status]}), Arc gets one grant per event."
        if not category:
            return "Not applied. Re-run this with `grant_category` to submit Arc's activity grant."
        stored = society.event_photos.get(event_id, [])
        if not stored:
            return "Not applied, Arc needs a photo. Upload one with `/event upload_activity_photo`, then re-run this."
        rubric = await database.rubrics.get_by_id(gid)
        if rubric is None:
            return "Not applied, run `/rubric setup` first."
        contact = await database.exec_details.get_by_id(interaction.user.id)
        if contact is None:
            return "Not applied, save your contact details first (`/exec set_details`), Arc needs them."
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (*RUBRIC_ERRORS, ValueError):
            return "Not applied, couldn't load the event from Rubric."
        if event.event_end_time is None:
            return "Not applied, the Rubric event has no end time."
        try:
            stored_photo = await stored_grant_file(stored)
        except GoogleHttpError:
            return "Not applied, couldn't load the uploaded photo from Google Drive, try again."
        if stored_photo is None:
            return ("Not applied, none of the uploaded photos are a PDF, PNG, JPG or JPEG. "
                    "Upload one with `/event upload_activity_photo`, then re-run this.")
        if bad := [name for _, _, name in receipts if grant_file_name(name) is None]:  # e.g. heic pil cant convert
            return f"Not applied, receipt {', '.join(bad)} {GRANT_FILE_ERROR} Replace it, then re-run this."
        if not await database.society.claim_grant(gid, "activity_grants", event_id, interaction.user.id):
            return "Already applied, Arc gets one grant per event."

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
            return f"{e} If it isnt there, run `/grant withdraw_activity` then try again."
        except Exception as e:
            await database.society.set_grant(gid, "activity_grants", event_id, None)  # or it stays "submitting" forever
            if not isinstance(e, (*RUBRIC_ERRORS, GoogleHttpError)):
                raise
            return f"Not submitted: {e}. Fix it and re-run this to try again."

        await database.society.set_grant(gid, "activity_grants", event_id, GrantSubmission(
            uuid=uuid, status="submitted", submitted_at=now(),
            submitted_by=interaction.user.id))
        # stop the exec queue nagging about this event's grant
        for request in await database.content_requests.list(gid):
            if request.rubric_event_id == event_id and not request.activity_grant_submitted:
                await database.content_requests.set_fields(gid, request.id, {"activity_grant_submitted": True})
        return f"Submitted to Arc (`{uuid}`). Check on it with `/event status {event_id}`."



    @app_commands.command(name="status", description="What an event still needs: form, photos, outstanding requests, activity grant.")
    @app_commands.describe(event_id="The event to check")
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
                else f"\nActivity grant deadline {fmt_dt(deadline)}, it's locked after that.")
        description = (stage + (f"\nGrant `{grant.uuid}`" if grant and grant.uuid else "") + lock + "\n"
                       + event_checklist(society, event_id, bool(event and event.logo_url), blockers, has_contact))
        await interaction.followup.send(embed=Embed(title=f"{event.event_name if event else 'Event'} `{event_id}`",
                                                    description=description[:4096], color=Color.blue()))

    @app_commands.command(name="list_events",
                        description="List events, or the dates of one recurring event.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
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
                        lines = ["Couldn't load its dates, try `/event list_events` with this ID."]
                    else:
                        ordered = sorted(occurrences, key=lambda o: o.event_start_time)
                        lines = [event_line(society, o.event_id, o.event_start_time) for o in ordered] or ["No dates yet."]
                    count = "" if isinstance(occurrences, BaseException) else f" · {len(occurrences)} dates"
                    for i, value in enumerate(chunk_lines(lines, SERIES_FIELD_LIMIT)):
                        yield Page(name=f"{event.event_name[:100]} (ID: {event.event_id}){count}" + (" (cont.)" if i else ""),
                                   value=value)
            view = await PaginationView.create(
                interaction, page_generator(), title="Events", items_per_page=EVENTS_PER_PAGE,
                description="Use the ID in `code` with commands like `/event prepare`.")
            await view.wait()
        else:
            if not recurring_event_id.isdigit():
                await interaction.followup.send(embed=error_embed("Invalid recurring event id."))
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
                title=f"Events of Recurring Event {recurring_event_id}", description="Every date in this series")
            await view.wait()

    @app_commands.command(name="upload_activity_photo",
                        description="Upload an event's activity photo for the activity grant, replaces the current one.")
    @app_commands.describe(event_id="Event ID the photo is from.", photo="Activity photo: PDF, PNG, JPG or JPEG.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def upload_activity_photo(self, interaction: Interaction, event_id: EventIdInput, photo: Attachment):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not grant_file_type(photo):
            await interaction.followup.send(embed=error_embed(f"The photo {GRANT_FILE_ERROR}"))
            return

        if await prepared_society(interaction, event_id) is None:
            return

        file_id = await save_to_drive(photo, "event_photos")
        saved, old = await database.society.set_event_photo(interaction.guild.id, event_id, file_id)
        if not saved:
            # event got culled meanwhile, dont leave orphaned photos in drive
            await delete_quietly(file_id)
            await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
            return
        await asyncio.gather(*(delete_quietly(f) for f in old))  # new photo replaces them

        await interaction.followup.send(embed=success_embed(f"Activity photo {'replaced' if old else 'saved'} for event {event_id}."))

    @app_commands.command(name="upload_marketing_photo",
                        description="Upload an event's marketing image (poster/post) for the activity grant.")
    @app_commands.describe(event_id="Event ID it's for.", image="PDF, PNG, JPG or JPEG, replaces the current one")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def upload_marketing_photo(self, interaction: Interaction, event_id: EventIdInput, image: Attachment):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not grant_file_type(image):
            await interaction.followup.send(embed=error_embed(f"The marketing image {GRANT_FILE_ERROR}"))
            return
        if await prepared_society(interaction, event_id) is None:
            return

        file_id = await save_to_drive(image, "event_marketing")
        saved, old = await database.society.set_event_marketing(interaction.guild.id, event_id, file_id)
        if not saved:
            await delete_quietly(file_id)  # event got culled meanwhile
            await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
            return
        if old:
            await delete_quietly(old)
        await interaction.followup.send(embed=success_embed(
            f"Marketing image {'replaced' if old else 'saved'} for event {event_id}."))

    @app_commands.command(name="cull",
                        description="Cull an event: removes non-ledger transactions, receipts, photos and the form.")
    @app_commands.describe(event_id="Event ID to cull.")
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
            f"Are you sure you want to cull event {event_id}? {CULL_WARNING}"), view=view)
        await view.wait()
        if not view.confirmed:
            await interaction.followup.send(embed=success_embed("Cull cancelled, nothing was deleted."))
            return

        if not await cull(interaction.guild, event_id):
            await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
            return

        await interaction.followup.send(embed=success_embed("Event has been culled."))

    @app_commands.command(name="archive", description="Archive a Rubric event.")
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
            await interaction.followup.send(embed=error_embed(f"Couldn't archive: {e}"))
            return
        await interaction.followup.send(embed=success_embed(f"Archived event {event_id}."))

    @app_commands.command(name="post_checkin",
                        description="Post a check-in button members press to check in with their verification info.")
    @app_commands.describe(event_id="Event ID to check in to.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def post_checkin(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        if await database.verify.get_settings(interaction.guild.id) is None:
            await interaction.followup.send(embed=error_embed("Verification must be set up first (`/verify setup`)."))
            return

        society = await database.society.get_settings(interaction.guild.id)
        if society is None or society.form_id_lookup.get(event_id) is None:
            await interaction.followup.send(embed=error_embed(f"Run `/event run {event_id}` first."))
            return

        if not isinstance(interaction.channel, Messageable):
            await interaction.followup.send(embed=error_embed("Can't send messages in this channel."))
            return

        title = f"Event {event_id}"
        if (rubric := await database.rubrics.get_by_id(interaction.guild.id)) is not None:
            try:
                title = (await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))).event_name[:200]
            except (*RUBRIC_ERRORS, KeyError, ValueError) as e:  # ID still works as a title, dont block check in
                logging.warning(f"Couldn't fetch the name of event {event_id}: {e!r}")
        message = await interaction.channel.send(embed=Embed(
            title=f"Check in: {title}",
            description="Press the button to check in. Your verified details go to the attendance form."
                        "\nNot verified yet? Run `/verify unsw_email` first.",
            color=Color.blurple()), view=CheckInView())
        await database.society.set_attendance_message(interaction.guild.id, message.id, event_id)
        await interaction.followup.send(embed=success_embed("Check-in message posted."))

    @app_commands.command(name="get_attendance_spreadsheet",
                        description="Retrieve attendance spreadsheet for given event ID.")
    @app_commands.describe(event_id="Event ID to get spreadsheet for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def get_attendance_spreadsheet(self, interaction: Interaction, event_id: EventIdInput):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_settings(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("You need to run `/event prepare <event_id>` first or"
                                  " run `/event run <event_id>` first (if you already ran `prepare`)."))
            return

        if event_id not in society.agm_events:
            attendance_file = await responses_to_excel(
                await attendance_records(interaction.guild.id, society, event_id))
            await interaction.followup.send(
                embed=success_embed(f"Retrieved attendance spreadsheet for event ID: {event_id}"),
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
            embed=success_embed(f"AGM attendance: {len(records)} responses, {verified_count} verified members."),
            file=File(await responses_to_excel(records), "AGM Attendance.xlsx"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Event(bot))
