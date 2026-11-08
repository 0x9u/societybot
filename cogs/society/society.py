from discord.ext import commands
from utils.categories import SOCIETY
from discord import (
    app_commands,
    Attachment,
    Interaction,
    EntityType,
    PrivacyLevel,
    File,
    NotFound,
    Embed,
    Color
)

import logging
import asyncio
import aiohttp

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from collections import deque

from database import database, Permission, SocietyConfig, Transaction
from database.society import GrantSubmission

from utils.embeds import success_embed, error_embed
from utils.society.google import (
    GoogleHttpError,
    delete_file_from_drive,
    download_file_from_drive,
    responses_to_excel
)
from utils.permissions import has_permission
from utils.society.rubric import (
    fetch_events,
    fetch_recurring_event_details,
    fetch_specific_event,
    submit_form,
    upload_file,
    RubricAPIError
)
from utils.society.grant_submissions import refresh_grants, withdraw_grant as withdraw_submission
from utils.society.grants import (ACTIVITY_GRANT_FORM_ID, GRANT_CATEGORIES, GrantEvidence,
                                  activity_grant_answers)
from views import PaginationView, PageGenerator, Page
from utils.society.society import (
    export_income_and_expenditure_spreadsheet,
    calculate_owings,
    owing_line,
    parse_zids,
    verified_zids,
    recent_event_ids,
    event_id_autocomplete,
    attendance_records
)


GRANT_STAGES = {"submitting": "⏳ Submitting activity grant", "submitted": "🕒 Waiting on activity grant",
                "approved": "✅ Activity grant approved", "rejected": "❌ Activity grant rejected"}

def non_alcohol_gst(t: Transaction) -> Decimal:
    # receipts give one GST figure, so the alcohol part's share of it is taken out proportionally
    amount = abs(t.amount)
    if not amount:
        return Decimal("0")
    return (abs(t.gst_amount) * (amount - t.alcohol_amount) / amount).quantize(Decimal("0.01"))


def event_stage(start: datetime | None, end: datetime | None, current: datetime, committed: bool,
                grant: GrantSubmission | None) -> str:
    if grant is not None:
        return GRANT_STAGES[grant.status]
    if committed:
        return "📒 Committed, no activity grant"
    if start is None:
        return "📋 Prepared (couldn't reach Rubric for its times)"
    if current < start:
        return "📅 Upcoming"
    if end is None or current <= end:
        return "🟢 Running"
    return "🏁 Ended, waiting to be committed"


async def delete_quietly(file_id: str) -> None:
    try:
        await delete_file_from_drive(file_id)
    except GoogleHttpError:
        logging.warning(f"Unable to delete file id: {file_id}")

class Society(commands.GroupCog, name="society", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="list_events",
                        description="List events or list events created from reoccuring event (if recurring_event_id is provided)",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    @app_commands.describe(recurring_event_id="Recurring event id (Event ID that is recurring)")
    async def list_events(self, interaction: Interaction, recurring_event_id: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if recurring_event_id is None:
            try:
                events = await fetch_events(rubric.session_id, rubric.society_id)
            except RubricAPIError as e:
                await interaction.followup.send(embed=error_embed(str(e)))
                return

            async def page_generator() -> PageGenerator:
                for event in events:
                    status = "Uninitiated"
                    str_event_id = str(event.event_id)
                    if str_event_id in society.form_id_lookup:
                        status = "Running"
                    elif str_event_id in society.event_transactions:
                        status = "Prepared"
                    
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id}) - {'Recurring' if event.is_recurring else 'One-time'}",
                        value=
                              f"Time: {event.event_time.strftime('%d/%m/%Y %H:%M')}"
                              f"\nStatus: **{status}**"
                              + (f"\n[Rubric Event URL]({event.purchase_url})" if event.purchase_url else ""))
            view = await PaginationView.create(
                interaction, page_generator(), title="Events", description="List of events")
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
                for event in recurring_events:
                    yield Page(
                        name=f"{event.event_name} - (ID: {event.event_id})",
                        value=f"Time: {event.event_start_time} - {event.event_end_time}")
            view = await PaginationView.create(
                interaction, page_generator(), 
                title=f"Events of Recurring Event {recurring_event_id}", description="List of events")
            await view.wait()

    @app_commands.command(name="prepare_event",
                        description="Prepares event by setting up event for accounting"
                        " and creating discord event.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to prepare.",
                           create_discord_event="Create discord event (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def prepare_event(self, interaction: Interaction, event_id: str, create_discord_event: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id."))
            return
        
        if str(event.society_id) != rubric.society_id:
            await interaction.followup.send(embed=error_embed("You're not the owner of this event!"))
            return
        
        if event.event_start_time < datetime.now(ZoneInfo("Australia/Sydney")):
            await interaction.followup.send(embed=error_embed("Event has already started."))
            return
        
        if event.event_end_time is None:
            await interaction.followup.send(embed=error_embed("Event has no end time."))
            return

        if event.event_end_time < datetime.now(ZoneInfo("Australia/Sydney")):
            await interaction.followup.send(embed=error_embed("Event has already ended."))
            return
        
        # 5 year check
        if event.event_end_time.year - event.event_start_time.year > 5:
            await interaction.followup.send(embed=error_embed("Event cannot be more than 5 years long."))
            return

        discord_event_id = None
        if create_discord_event:
            discord_event = await interaction.guild.create_scheduled_event(
                name=event.event_name,
                description=(
                    event.event_description[:997] + "..."
                    if len(event.event_description) > 1000 else event.event_description),
                start_time=event.event_start_time,
                end_time=event.event_end_time,
                entity_type=EntityType.external,
                location=event.event_address,
                privacy_level=PrivacyLevel.guild_only
            )
            discord_event_id = discord_event.id
        
        society = await database.society.prepare_event(interaction.guild.id, event_id, discord_event_id)
        try:
            old_discord_event_id = society.discord_event_id_lookup.get(event_id)
            if old_discord_event_id is not None:
                old_discord_event = await interaction.guild.fetch_scheduled_event(old_discord_event_id)
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Couldn't delete discord event for event {event_id}.")
        
        # make most recent
        if (event.event_name, event_id) in recent_event_ids[interaction.guild.id]:
            recent_event_ids[interaction.guild.id].remove((event.event_name, event_id))
        
        recent_event_ids[interaction.guild.id].appendleft((event.event_name, event_id))

        await interaction.followup.send(embed=success_embed("Event has been prepared."))
    
    @app_commands.command(name="commit_event",
                        description="Commit event, copies all transactions to ledger"
                        " (unless false) and returns event summary.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(event_id="Event ID to commit.",
                           push_to_ledger="Push to ledger (Default: True)",
                           grant_category="Activity grant category, with photo this submits Arc's activity grant (once per event)",
                           photo="A photo of the event for the activity grant",
                           joint_with="Other clubs or programs that ran this with you",
                           attendance_fees="What attendees paid, if anything (default: worked out from income)")
    @app_commands.choices(grant_category=[app_commands.Choice(name=c, value=c) for c in GRANT_CATEGORIES])
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def commit_event(self, interaction: Interaction, event_id: str, push_to_ledger: bool = True,
                           grant_category: str | None = None, photo: Attachment | None = None,
                           joint_with: app_commands.Range[str, 1, 500] | None = None,
                           attendance_fees: app_commands.Range[str, 1, 500] | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)
        
        if event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return
        
        if event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("No attendance form detected.\n"
                "You need to run `/attendance run_event <event_id>` to generate attendance"))
            return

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
            await database.society.commit_events_to_ledger(interaction.guild.id, society, event_id)
            await database.society.mark_event_committed(interaction.guild.id, event_id)
            grant = await self._apply_for_grant(
                interaction, society, event_id, grant_category, photo, joint_with, attendance_fees,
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
                               category: str | None, photo: Attachment | None, joint_with: str | None,
                               fees: str | None, *, arc_members: int, attendees: int, transactions: list,
                               attendance: bytes, breakdown: bytes,
                               receipts: list[tuple[str | None, bytes, str]]) -> str:
        assert interaction.guild is not None
        gid = interaction.guild.id
        existing = society.activity_grants.get(event_id)
        if existing is not None:
            return f"Already applied ({GRANT_STAGES[existing.status]}), Arc gets one grant per event."
        if not (category and photo):
            return "Not applied. Re-run this with `grant_category` and `photo` to submit Arc's activity grant."
        if not (photo.content_type or "").startswith("image/"):
            return "Not applied, the photo has to be an image."
        rubric = await database.rubrics.get_by_id(gid)
        if rubric is None:
            return "Not applied, run `/rubric setup` first."
        verified = await database.verify.get_verified_user_by_id(gid, interaction.user.id)
        if verified is None:
            return "Not applied, verify yourself first (`/verify`), Arc needs the submitter's name and email."
        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError, aiohttp.ClientError, asyncio.TimeoutError):
            return "Not applied, couldn't load the event from Rubric."
        if event.event_end_time is None:
            return "Not applied, the Rubric event has no end time."
        if not await database.society.claim_grant(gid, "activity_grants", event_id, interaction.user.id):
            return "Already applied, Arc gets one grant per event."

        expenses = [t for t in transactions if t.type == "DR"]
        income = sum((abs(t.amount) for t in transactions if t.type == "CR"), Decimal("0"))
        try:
            photo_url = await upload_file(await photo.read(), photo.filename)
            attendance_url, breakdown_url, *receipt_urls = await asyncio.gather(
                upload_file(attendance, "Attendance.xlsx"), upload_file(breakdown, "Income and expenditure.xlsx"),
                *(upload_file(data, name) for _, data, name in receipts))
            descriptions = [society.transactions[tid].description if tid in society.transactions else name
                            for tid, _, name in receipts]
            url_by_transaction = {tid: url for (tid, _, _), url in zip(receipts, receipt_urls) if tid}
            evidence = GrantEvidence(
                event_id=event.event_id, event_name=event.event_name, event_start=event.event_start_time,
                event_end=event.event_end_time, description=event.event_description, category=category,
                contact_name=verified.name, contact_email=verified.email, arc_members=arc_members,
                attendees=attendees, attendance_fees=fees or ("Free" if income == 0 else "See the income breakdown"),
                attendance_url=attendance_url, photo_url=photo_url,
                expenditure=sum((abs(t.amount) for t in expenses), Decimal("0")),
                expenditure_gst=sum((non_alcohol_gst(t) for t in expenses), Decimal("0")), income=income,
                breakdown_url=breakdown_url, marketing_url=event.logo_url or photo_url,
                receipts=list(zip(descriptions, receipt_urls)), joint_with=joint_with,
                alcohol=sum((t.alcohol_amount for t in expenses), Decimal("0")),
                overseas=[(t.description, t.foreign_amount, abs(t.amount), url_by_transaction.get(t.id))
                          for t in expenses if t.foreign_amount])
            uuid = await submit_form(rubric.session_id, rubric.society_id, ACTIVITY_GRANT_FORM_ID,
                                     activity_grant_answers(evidence))
        except (RubricAPIError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            await database.society.set_grant(gid, "activity_grants", event_id, None)
            return f"Not submitted: {e}. Fix it and re-run this to try again."

        await database.society.set_grant(gid, "activity_grants", event_id, GrantSubmission(
            uuid=uuid, status="submitted", submitted_at=datetime.now(ZoneInfo("Australia/Sydney")),
            submitted_by=interaction.user.id))
        # stop the exec queue nagging about this event's grant
        for request in await database.content_requests.list(gid):
            if request.rubric_event_id == event_id and not request.activity_grant_submitted:
                await database.content_requests.set_fields(gid, request.id, {"activity_grant_submitted": True})
        return f"Submitted to Arc (`{uuid}`). Check on it with `/society event_status {event_id}`."

    @app_commands.command(name="event_status", description="Where events are at: running, committed, activity grant...",
                          extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Just this event (default: every prepared event)")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def event_status(self, interaction: Interaction, event_id: str | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        event_ids = [event_id] if event_id else list(society.event_transactions)
        if event_id and event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return
        rubric = await database.rubrics.get_by_id(gid)
        grants = await refresh_grants(gid, "activity_grants", society.activity_grants, rubric)

        async def load(eid: str):
            if rubric is None:
                return None
            try:
                return await fetch_specific_event(rubric.session_id, rubric.society_id, int(eid))
            except (RubricAPIError, ValueError, aiohttp.ClientError, asyncio.TimeoutError):
                return None
        events = await asyncio.gather(*(load(eid) for eid in event_ids))
        current = datetime.now(ZoneInfo("Australia/Sydney"))

        async def pages() -> PageGenerator:
            for eid, event in zip(event_ids, events):
                stage = event_stage(event.event_start_time if event else None, event.event_end_time if event else None,
                                    current, eid in society.committed_events, grants.get(eid))
                grant = grants.get(eid)
                yield Page(name=f"{event.event_name if event else 'Event'} `{eid}`",
                           value=stage + (f"\nGrant `{grant.uuid}`" if grant and grant.uuid else ""))
        view = await PaginationView.create(interaction, pages(), title="Event status", ephemeral=True,
                                           no_results_msg="No prepared events, run `/society prepare_event`.")
        await view.wait()

    @app_commands.command(name="withdraw_grant",
                          description="Withdraw an event's Arc activity grant, only while Arc hasn't approved it.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def withdraw_grant(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        society = await database.society.get_by_id(gid) or SocietyConfig(_id=gid)
        grant = society.activity_grants.get(event_id)
        if grant is None:
            await interaction.followup.send(embed=error_embed("This event has no activity grant."))
            return
        problem = await withdraw_submission(gid, "activity_grants", event_id, grant, await database.rubrics.get_by_id(gid))
        if problem:
            await interaction.followup.send(embed=error_embed(problem))
            return
        for request in await database.content_requests.list(gid):
            if request.rubric_event_id == event_id and request.activity_grant_submitted:
                await database.content_requests.set_fields(gid, request.id, {"activity_grant_submitted": False})
        await interaction.followup.send(embed=success_embed(
            "Activity grant withdrawn. Re-run `/society commit_event` with the grant options to submit it again."))

    @app_commands.command(name="cull_event",
                        description="Cull event. Removes all transactions not in ledger,"
                        " deletes all receipts, and removes form.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(event_id="Event ID to cull.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EXEC)
    async def cull_event(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        current = await database.society.get_by_id(interaction.guild.id)
        if current is not None and event_id in current.activity_grants:
            await interaction.followup.send(embed=error_embed(
                "This event has an Arc activity grant using its receipts and attendance. Run "
                f"`/society withdraw_grant {event_id}` first (not possible once Arc approves it)."))
            return

        society = await database.society.cull_event(interaction.guild.id, event_id)
        
        if society is None:
            await interaction.followup.send(embed=error_embed("You need to run `/society prepare_event <event_id>` first"))
            return

        transactions = [society.transactions[t] for t in society.event_transactions[event_id]]
        file_ids = [society.form_id_lookup.get(event_id), *(t.receipt_id for t in transactions)]
        await asyncio.gather(*(delete_quietly(f) for f in file_ids if f is not None))

        # delete discord event
        try:
            if society.discord_event_id_lookup.get(event_id):
                old_discord_event = await interaction.guild.fetch_scheduled_event(society.discord_event_id_lookup[event_id])
                await old_discord_event.delete()
        except NotFound:
            logging.warning(f"Unable to delete event id: {society.discord_event_id_lookup[event_id]}")

        history = recent_event_ids[interaction.guild.id]
        recent_event_ids[interaction.guild.id] = deque(
            filter(lambda x: x[1] != event_id, history), maxlen=history.maxlen)

        await interaction.followup.send(embed=success_embed("Event has been culled."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Society(bot))
