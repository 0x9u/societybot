from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, File, Embed, Color, RawReactionActionEvent, Forbidden, HTTPException
from discord.abc import Messageable

import logging

import qrcode
import io
import asyncio

from database import database, Permission, SocietyConfig

from utils.embeds import success_embed, error_embed, dm_quietly
from utils.society.google import (
    GoogleHttpError,
    copy_shared_file_to_drive,
    delete_file_from_drive,
    create_default_google_form,
    generate_form_link,
    get_google_drive_email,
    responses_to_excel,
    ensure_zid_question,
    submit_form_response
)
from utils.permissions import has_permission
from utils.society.rubric import fetch_specific_event, RubricAPIError
from views import PaginationView, PageGenerator, Page
from utils.society.society import (FormIDInput, event_id_autocomplete, parse_zids, verified_zids,
                           verified_answers, event_form_id, attendance_records)
from utils.email import EMAIL_REGEX


def qrcode_file(link: str) -> File:
    buf = io.BytesIO()
    qrcode.make(link).save(buf, format="PNG")
    buf.seek(0)
    return File(buf, filename="qrcode.png")

class Attendance(commands.GroupCog, name="attendance", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="get_shareable_email", description="Get email to share form with",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_shareable_email(self, interaction: Interaction):
        await interaction.response.defer()
        email = await get_google_drive_email()
        await interaction.followup.send(embed=success_embed(f"Email: {email}"))

    @app_commands.command(name="set_default_form", description="Sets default form to use for events",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_default_form(self, interaction: Interaction, form_id: FormIDInput):
        assert interaction.guild is not None
        await interaction.response.defer()

        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)

        if society.default_form_id:
            try:
                await delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete default form id: {society.default_form_id}")

        try:
            default_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        # NOTE: this is fine, its atomic
        society.default_form_id = default_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))

    @app_commands.command(name="set_form", description="Sets form to use specifically for an event",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def set_form(self, interaction: Interaction, form_id: FormIDInput, event_id: str):
        assert interaction.guild is not None
        
        await interaction.response.defer()
        guild_id = interaction.guild.id
        society = await database.society.get_by_id(guild_id) or SocietyConfig(_id=guild_id)

        if event_id not in society.event_transactions:
            await interaction.followup.send(
                embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        if society.form_id_lookup.get(event_id):
            try:
                await delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete form id: {society.form_id_lookup[event_id]}")

        try:
            form_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        await ensure_zid_question(form_id)
        await database.society.set_form_id_for_event(guild_id, event_id, form_id)
        await interaction.followup.send(
            embed=success_embed("Form link has been set."
                                f" Run `/attendance run_event {event_id}` to generate the QR code for the new form."))

    @app_commands.command(name="add_event_form_editor", description="Add event form editor.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(email="Editor's email address to add.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def add_event_form_editor(self, interaction: Interaction, email: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if EMAIL_REGEX.match(email) is None:
            await interaction.followup.send(
                embed=error_embed("Invalid email."))
            return
        await database.society.add_form_editor(interaction.guild.id, email)
        await interaction.followup.send(
            embed=success_embed("Event form editor has been added.\n"
                                "**NOTE:** For any created event, you will need"
                                " to run `/society prepare_event <event_id>` again"
                                "to ensure its shared with the editor's email."))

    @app_commands.command(name="remove_event_form_editor", description="Remove event form editor.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(email="Editor's email address to remove.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def remove_event_form_editor(self, interaction: Interaction, email: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        await database.society.remove_form_editor(interaction.guild.id, email)
        await interaction.followup.send(
            embed=success_embed("Event form editor has been removed."
                                "**NOTE:** For any created event, you will need to run `/society prepare_event <event_id>` again"
                                "to ensure the editor's email is removed or"
                                "you can remove the email manually from the form if you have access."))

    @app_commands.command(name="list_event_form_editors", description="Set default form.",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def list_event_form_editors(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        async def page_generator() -> PageGenerator:
            for form_editor in society.form_editors:
                yield Page(
                    name=f"{form_editor}",
                    value=f"")

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Event form editors",
            description="List of event form editors."
        )
        await view.wait()

    @app_commands.command(name="run_event", description="Run event.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to run.",
                           replace="Replace existing form (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def run_event(self, interaction: Interaction, event_id: str, replace: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer()

        # create qr code,
        # create google form

        rubric = await database.rubrics.get_by_id(interaction.guild.id)
        if not rubric:
            await interaction.followup.send(embed=error_embed("Please setup rubric first"))
            return

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if event_id not in society.event_transactions:
            await interaction.followup.send(embed=error_embed(f"You need to run `/society prepare_event {event_id}` first"))
            return

        try:
            event = await fetch_specific_event(rubric.session_id, rubric.society_id, int(event_id))
        except (RubricAPIError, ValueError):
            await interaction.followup.send(embed=error_embed("Invalid event id"))
            return

        default_form_id = society.default_form_id
        if default_form_id is None and (replace or event_id not in society.form_id_lookup):
            await interaction.followup.send(embed=error_embed("You need to run `/attendance set_default_form` first"))
            return

        try:
            if event_id in society.form_id_lookup and replace:
                await delete_file_from_drive(society.form_id_lookup[event_id])
        except GoogleHttpError:
            logging.warning(
                f"Unable to delete old form id: {society.form_id_lookup[event_id]}")

        form_id: str
        if default_form_id is not None and (replace or event_id not in society.form_id_lookup):
            form_id = await create_default_google_form(
                event.event_name, default_form_id, society.form_editors)
        else:
            form_id = society.form_id_lookup[event_id]

        form_link = await generate_form_link(form_id)
        await database.society.set_form_id_for_event(interaction.guild.id, event_id, form_id)

        await interaction.followup.send(file=qrcode_file(form_link),
                    embed=success_embed(f"[Form Link]({form_link}) and QR code have been generated."))
    
    @app_commands.command(name="get_attendance_spreadsheet",
                        description="Retrieve attendance spreadsheet for given event ID.",
                        extras={"permission" : Permission.EVENT})
    @app_commands.describe(event_id="Event ID to get spreadsheet for.")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def get_attendance_spreadsheet(self, interaction: Interaction, event_id: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        
        society = await database.society.get_by_id(interaction.guild.id)
        if not society or event_id not in society.form_id_lookup:
            await interaction.followup.send(
                embed=error_embed("You need to run `/society prepare_event <event_id>` first or"
                                  " run `/attendance run_event <event_id>` first (if you already ran `prepare_event`)."))
            return
        
        attendance_file = await responses_to_excel(
            await attendance_records(interaction.guild.id, society, event_id))
        await interaction.followup.send(
            embed=success_embed(f"Retrieved attendance spreadsheet for event ID: {event_id}"),
            file=File(attendance_file, "Attendance Spreadsheet.xlsx")
        )

    @app_commands.command(name="run_agm", description="Create AGM attendance form and QR code.",
                        extras={"permission": Permission.EXEC})
    @app_commands.describe(replace="Replace existing AGM form (Default: False).")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def run_agm(self, interaction: Interaction, replace: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer()

        society = await database.society.get_by_id(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        if society.agm_form_id is None or replace:
            if society.default_form_id is None:
                await interaction.followup.send(embed=error_embed("You need to run `/attendance set_default_form` first"))
                return

            if society.agm_form_id is not None:
                try:
                    await delete_file_from_drive(society.agm_form_id)
                except GoogleHttpError:
                    logging.warning(f"Unable to delete old AGM form id: {society.agm_form_id}")

            form_id = await create_default_google_form(
                f"{interaction.guild.name} AGM", society.default_form_id, society.form_editors)
            await database.society.set_agm_form_id(interaction.guild.id, form_id)
        else:
            form_id = society.agm_form_id

        form_link = await generate_form_link(form_id)
        await interaction.followup.send(file=qrcode_file(form_link),
                    embed=success_embed(f"[AGM Form Link]({form_link}) and QR code have been generated."))

    @app_commands.command(name="get_agm_attendance",
                        description="Export AGM attendance list with verified member status for reaffiliation.",
                        extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def get_agm_attendance(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_by_id(interaction.guild.id)
        if society is None or society.agm_form_id is None:
            await interaction.followup.send(embed=error_embed("You need to run `/attendance run_agm` first"))
            return

        records, members = await asyncio.gather(
            attendance_records(interaction.guild.id, society, "agm"), verified_zids(interaction.guild.id))
        for record in records:
            zids, _ = parse_zids([record])
            record["Verified member"] = "Yes" if zids & members else "No"

        verified_count = sum(record["Verified member"] == "Yes" for record in records)
        await interaction.followup.send(
            embed=success_embed(f"AGM attendance: {len(records)} responses, {verified_count} verified members."),
            file=File(await responses_to_excel(records), "AGM Attendance.xlsx"))


    @app_commands.command(name="post_checkin",
                        description="Post a message members react to with ✅ to check in using their verification info.",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(event_id="Event ID to check in to (leave empty with agm=True for the AGM).",
                           agm="Check in to the AGM form instead (Default: False).")
    @app_commands.guild_only()
    @app_commands.autocomplete(event_id=event_id_autocomplete)
    @has_permission(Permission.EVENT)
    async def post_checkin(self, interaction: Interaction, event_id: str | None = None, agm: bool = False):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        event_key = "agm" if agm else event_id
        if event_key is None:
            await interaction.followup.send(embed=error_embed("Give an event id, or set agm to True."))
            return

        if await database.verify.get_by_id(interaction.guild.id) is None:
            await interaction.followup.send(embed=error_embed("Verification must be set up first (`/verify setup`)."))
            return

        society = await database.society.get_by_id(interaction.guild.id)
        if society is None or event_form_id(society, event_key) is None:
            await interaction.followup.send(embed=error_embed(
                "Run `/attendance run_agm` first." if agm else f"Run `/attendance run_event {event_id}` first."))
            return

        if not isinstance(interaction.channel, Messageable):
            await interaction.followup.send(embed=error_embed("Can't send messages in this channel."))
            return

        title = f"{interaction.guild.name} AGM" if agm else f"Event {event_id}"
        message = await interaction.channel.send(embed=Embed(
            title=f"Check in: {title}",
            description=f"React with {CHECKIN_EMOJI} to mark your attendance."
                        "\nYour verified name, zID and email are submitted to the attendance form for you."
                        "\nNot verified yet? Run `/verify` first.",
            color=Color.blurple()))
        await message.add_reaction(CHECKIN_EMOJI)
        await database.society.set_attendance_message(interaction.guild.id, message.id, event_key)
        await interaction.followup.send(embed=success_embed("Check-in message posted."))

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: RawReactionActionEvent):
        if payload.guild_id is None or str(payload.emoji) != CHECKIN_EMOJI or payload.user_id == self.bot.user.id:
            return

        society = await database.society.get_for_checkin(payload.guild_id, payload.message_id)
        event_key = society.attendance_messages.get(str(payload.message_id)) if society else None
        if society is None or event_key is None:
            return

        user = self.bot.get_user(payload.user_id) or await self.bot.fetch_user(payload.user_id)
        verified = await database.verify.get_verified_user_by_id(payload.guild_id, payload.user_id)
        if verified is None:
            await dm_quietly(user, error_embed("You need to verify first (`/verify`) before checking in, then react again."))
            return

        if society.reaction_attendance.get(event_key, {}).get(str(payload.user_id)) is not None:
            return  # already checked in

        form_id = event_form_id(society, event_key)
        submitted = False
        if form_id is not None:
            try:
                submitted = await submit_form_response(form_id, verified_answers(verified))
            except Exception:
                logging.exception(f"Couldn't submit check-in to form {form_id}")

        if not await database.society.record_reaction_attendance(payload.guild_id, event_key, payload.user_id, submitted):
            return
        await dm_quietly(user, success_embed(
            "You're checked in." + ("" if submitted else " (Saved by the bot; it's added when the attendance list is exported.)")))


CHECKIN_EMOJI = "✅"


async def setup(bot: commands.Bot):
    await bot.add_cog(Attendance(bot))
