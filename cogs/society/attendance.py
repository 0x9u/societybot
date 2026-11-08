from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, File, RawReactionActionEvent

import logging

import qrcode
import io

from database import database, Permission, SocietyConfig

from utils.embeds import success_embed, error_embed, dm_quietly
from utils.society.google import (
    GoogleHttpError,
    copy_shared_file_to_drive,
    delete_file_from_drive,
    form_link_is_public,
    get_google_drive_email,
    ensure_zid_question,
    submit_form_response
)
from utils.permissions import has_permission
from views import PaginationView, PageGenerator, Page
from utils.society.society import (FormIDInput, verified_answers, event_form_id, prepared_society)
from utils.email import EMAIL_REGEX


def qrcode_file(link: str) -> File:
    buf = io.BytesIO()
    qrcode.make(link).save(buf, kind="PNG")
    buf.seek(0)
    return File(buf, filename="qrcode.png")

class Attendance(commands.GroupCog, name="attendance", group_extras={"category": SOCIETY}):
    form_group = app_commands.Group(name="form", description="Attendance forms")

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: RawReactionActionEvent):
        if payload.guild_id is None or str(payload.emoji) != CHECKIN_EMOJI or self.bot.user is None or payload.user_id == self.bot.user.id:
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

    @form_group.command(name="set_default", description="Sets default form to use for events",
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

        try:
            if not await form_link_is_public(form_id):
                await interaction.followup.send(embed=error_embed(
                    "Unable to open the form via its link. Make sure it's published and doesn't require sign in."))
                return
            default_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        if society.default_form_id:
            try:
                await delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete default form id: {society.default_form_id}")

        # NOTE: this is fine, its atomic
        society.default_form_id = default_id
        await database.society.update_by_id(guild_id, society, upsert=True)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))

    @form_group.command(name="set", description="Sets form to use specifically for an event",
                        extras={"permission": Permission.EVENT})
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def set_form(self, interaction: Interaction, form_id: FormIDInput, event_id: str):
        assert interaction.guild is not None
        
        await interaction.response.defer()
        guild_id = interaction.guild.id
        if (society := await prepared_society(interaction, event_id)) is None:
            return

        try:
            form_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot acocunt."))
            return

        await ensure_zid_question(form_id)
        if society.form_id_lookup.get(event_id):
            try:
                await delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete form id: {society.form_id_lookup[event_id]}")

        await database.society.set_form_id_for_event(guild_id, event_id, form_id)
        await interaction.followup.send(
            embed=success_embed("Form link has been set."
                                f" Run `/event run {event_id}` to generate the QR code for the new form."))

    @form_group.command(name="add_editor", description="Add event form editor.",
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
                                " to run `/event prepare <event_id>` again"
                                "to ensure its shared with the editor's email."))

    @form_group.command(name="remove_editor", description="Remove event form editor.",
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
                                "**NOTE:** For any created event, you will need to run `/event prepare <event_id>` again"
                                "to ensure the editor's email is removed or"
                                "you can remove the email manually from the form if you have access."))

    @form_group.command(name="list_editors", description="List event form editors.",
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
                    value="")

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Event form editors",
            description="List of event form editors."
        )
        await view.wait()

    @form_group.command(name="shareable_email", description="Get email to share form with",
                        extras={"permission": Permission.EVENT})
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_shareable_email(self, interaction: Interaction):
        await interaction.response.defer()
        email = await get_google_drive_email()
        await interaction.followup.send(embed=success_embed(f"Email: {email}"))


CHECKIN_EMOJI = "✅"


async def setup(bot: commands.Bot):
    await bot.add_cog(Attendance(bot))
