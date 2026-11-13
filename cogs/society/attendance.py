from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction, File, ButtonStyle, HTTPException
from discord.ui import View, Button, button

import logging

import qrcode
import io

from database import database, Permission, SocietyConfig

from utils.embeds import success_embed, error_embed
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
from utils.society.society import (EventIdInput, FormIDInput, verified_answers, prepared_society)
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

    async def cog_load(self):
        # NOTE: persistent views need re-registering every start or their buttons die w/ the old process
        self.bot.add_view(CheckInView())

    @form_group.command(name="set_default", description="Sets default form to use for events")
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_default_form(self, interaction: Interaction, form_id: FormIDInput):
        assert interaction.guild is not None
        await interaction.response.defer()

        guild_id = interaction.guild.id
        society = await database.society.get_settings(guild_id) or SocietyConfig(_id=guild_id)

        try:
            if not await form_link_is_public(form_id):
                await interaction.followup.send(embed=error_embed(
                    "Couldn't open the form from its link. Check it's published and doesn't need sign in."))
                return
            default_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot account."))
            return

        if society.default_form_id:
            try:
                await delete_file_from_drive(society.default_form_id)
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete default form id: {society.default_form_id}")

        await database.society.set_default_form_id(guild_id, default_id)
        await interaction.followup.send(embed=success_embed("Default form link has been set"))

    @form_group.command(name="set", description="Sets form to use specifically for an event")
    @app_commands.describe(form_id="Google form link")
    @app_commands.rename(form_id="form_link")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def set_form(self, interaction: Interaction, form_id: FormIDInput, event_id: EventIdInput):
        assert interaction.guild is not None
        
        await interaction.response.defer()
        guild_id = interaction.guild.id
        if (society := await prepared_society(interaction, event_id)) is None:
            return

        try:
            form_id = await copy_shared_file_to_drive(form_id)
        except GoogleHttpError:
            await interaction.followup.send(
                embed=error_embed("Invalid form link or you didn't share it with the bot account."))
            return

        await ensure_zid_question(form_id)
        if society.form_id_lookup.get(event_id):
            try:
                await delete_file_from_drive(society.form_id_lookup[event_id])
            except GoogleHttpError:
                logging.warning(
                    f"Unable to delete form id: {society.form_id_lookup[event_id]}")

        await database.society.set_form_id_for_event(guild_id, event_id, form_id,
                                                     society.reaction_attendance.get(event_id, {}))
        await interaction.followup.send(
            embed=success_embed("Form link has been set."
                                f" Run `/event run {event_id}` to generate the QR code for the new form."))

    @form_group.command(name="add_editor", description="Add event form editor.")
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
                                "**NOTE:** Only forms created from now on are shared with them,"
                                " share existing forms by hand."))

    @form_group.command(name="remove_editor", description="Remove event form editor.")
    @app_commands.describe(email="Editor's email address to remove.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def remove_event_form_editor(self, interaction: Interaction, email: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        await database.society.remove_form_editor(interaction.guild.id, email)
        await interaction.followup.send(
            embed=success_embed("Removed. They can still open forms already shared with them."))

    @form_group.command(name="list_editors", description="List event form editors.")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def list_event_form_editors(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)

        society = await database.society.get_settings(interaction.guild.id) or SocietyConfig(_id=interaction.guild.id)

        async def page_generator() -> PageGenerator:
            for form_editor in society.form_editors:
                yield Page(
                    name=f"{form_editor}",
                    value="​")  # discord rejects empty field value

        view = await PaginationView.create(
            interaction, page_generator(),
            title="Event form editors",
            description="List of event form editors."
        )
        await view.wait()

    @form_group.command(name="shareable_email", description="Get email to share form with")
    @app_commands.guild_only()
    @has_permission(Permission.EVENT)
    async def get_shareable_email(self, interaction: Interaction):
        await interaction.response.defer()
        email = await get_google_drive_email()
        await interaction.followup.send(embed=success_embed(f"Email: {email}"))


class CheckInView(View):
    """posted by /event post_checkin, one custom_id for every post, the message id says which event"""
    def __init__(self):
        super().__init__(timeout=None)

    @button(label="Check in", style=ButtonStyle.success, custom_id="attendance:checkin")
    async def check_in(self, interaction: Interaction, _: Button):
        assert interaction.guild_id is not None and interaction.message is not None
        message_id = interaction.message.id
        society = await database.society.get_for_checkin(interaction.guild_id, message_id)
        event_key = society.attendance_messages.get(str(message_id)) if society else None
        if society is None or event_key is None:  # /event finish (or archive) removed it
            await interaction.response.send_message(embed=error_embed("Check-in has closed."), ephemeral=True)
            try:
                await interaction.message.edit(view=None)
            except HTTPException:
                logging.warning(f"Couldn't remove the button from closed check-in {message_id}")
            return

        verified = await database.verify.get_verified_user_by_id(interaction.guild_id, interaction.user.id)
        if verified is None:
            await interaction.response.send_message(embed=error_embed(
                "Verify first with `/verify unsw_email`, then press again."), ephemeral=True)
            return
        if society.reaction_attendance.get(event_key, {}).get(str(interaction.user.id)) is not None:
            await interaction.response.send_message(embed=error_embed("You're already checked in."), ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)  # form submission can take over 3s
        # claimed before submitting so a double press cant send the form twice
        if not await database.society.record_reaction_attendance(interaction.guild_id, event_key, interaction.user.id, False):
            await interaction.followup.send(embed=error_embed("You're already checked in."), ephemeral=True)
            return
        form_id = society.form_id_lookup.get(event_key)
        submitted = False
        if form_id is not None:
            try:
                submitted = await submit_form_response(form_id, verified_answers(verified))
            except Exception:
                logging.exception(f"Couldn't submit check-in to form {form_id}")
        if submitted:
            await database.society.mark_reaction_submitted(interaction.guild_id, event_key, interaction.user.id)
        await interaction.followup.send(embed=success_embed(
            "You're checked in." + ("" if submitted else " It'll be added to the form when attendance is exported.")), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Attendance(bot))
