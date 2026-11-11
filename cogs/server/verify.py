from discord.ext import commands
from utils.categories import SERVER
from discord import (
    app_commands,
    Interaction,
    Role,
    TextChannel,
    NotFound,
    Embed,
    User,
    Member,
    Attachment,
    File,
    Forbidden,
    HTTPException,
    ButtonStyle,
    PartialMessage
)
from discord.abc import Messageable
from discord.ui import Button, View
from discord.utils import maybe_coroutine

from functools import partial
import io
import re
import aiohttp
import pandas as pd
from pandas.errors import ParserError, EmptyDataError
from collections import defaultdict

import logging

from database import database, VerifyConfig, VerifiedUser, Permission
from utils.embeds import error_embed, success_embed
from utils.society.rubric import fetch_memberships, RubricAPIError
from database.rubric import RubricConfig, CachedMembership, MembershipCache
from datetime import datetime, timezone
from typing import Any, Callable
from utils.email import UNSW_EMAIL_REGEX, ZID_REGEX
from utils.permissions import has_permission
from utils.server.antinuke import DANGEROUS_PERMISSIONS

from modals.verify import NonUNSWForm, UNSWForm, UNSWRubricForm, UNSWZidForm

from views.pagination import PageGenerator, PaginationView, Page

MEMBERSHIP_CACHE_MAX_AGE = 24 * 60 * 60
MEMBERSHIP_REFETCH_MIN_AGE = 60

async def require_verify(interaction: Interaction) -> VerifyConfig | None:
    assert interaction.guild_id is not None
    server_config = await database.verify.get_by_id(interaction.guild_id)
    if server_config is None:
        await interaction.followup.send(embed=error_embed("Please setup verification first (run `/verify setup`)"))
    return server_config


NO_MATCHING_MEMBERSHIP = ("Couldn't find a rubric membership matching those details."
                          " If your rubric account has no phone number, use `/verify unsw_email` instead.")

# keys are the names of the commands on Verify
METHODS = {
    "unsw_email": "UNSW Email",
    "nonunsw": "Non UNSW",
    "unsw_rubric": "Rubric (Membership ID)",
    "unsw_zid": "Rubric (zID + Phone)",
}
CANCEL_LABEL = "Cancel Non UNSW Request"
ALREADY_REQUESTED = f"You already signed up as a non UNSW user (press **{CANCEL_LABEL}** on the verify menu to cancel it!)"


async def method_disabled(interaction: Interaction, server_config: VerifyConfig, method: str) -> bool:
    if method not in server_config.disabled_methods:
        return False
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send(embed=error_embed("This verification method is turned off on this server."), ephemeral=True)
    return True


class VerifyMenu(View):
    """Posted in a channel for anyone to use, each button runs the same flow as its slash command and replies privately."""
    def __init__(self, cog: "Verify", disabled_methods: list[str]):
        super().__init__(timeout=None)
        self.cog = cog
        for method, label in METHODS.items():
            off = method in disabled_methods
            item = Button(label=label, style=ButtonStyle.secondary if off else ButtonStyle.primary, disabled=off,
                          custom_id=f"verify:menu:{method}")
            item.callback = partial(self.run, method)
            self.add_item(item)
        # never greyed out, a pending request must stay cancellable after non UNSW is turned off
        cancel = Button(label=CANCEL_LABEL, style=ButtonStyle.danger, custom_id="verify:menu:nonunsw_cancel", row=1)
        cancel.callback = partial(self.run, "nonunsw_cancel")
        self.add_item(cancel)

    async def run(self, method: str, interaction: Interaction):
        command: Any = getattr(self.cog, method)
        try:
            # a command's cooldown doesn't run when it's called from a button
            for check in command.checks:
                await maybe_coroutine(check, interaction)
        except app_commands.CommandOnCooldown as error:
            await interaction.response.send_message(
                embed=error_embed(f"You're doing that too often, wait {error.retry_after:.0f} seconds."), ephemeral=True)
            return

        if method != "unsw_rubric":
            await command.callback(self.cog, interaction)
            return

        # the slash command takes these as options, a button has to ask for them
        form = UNSWRubricForm()
        await interaction.response.send_modal(form)
        if await form.wait() or form.submit_interaction is None:
            return
        interaction.extras["submit_interaction"] = form.submit_interaction
        await command.callback(self.cog, form.submit_interaction, form.membership_id.value, form.phone_number.value)

    async def on_error(self, interaction: Interaction, error: Exception, item) -> None:
        logging.error(f"Verify menu button failed: {error!r}", exc_info=error)
        target = interaction.extras.get("submit_interaction", interaction)  # a form's spinner needs clearing, not the button
        send = target.followup.send if target.response.is_done() else target.response.send_message
        await send(embed=error_embed("Something went wrong, try again."), ephemeral=True)


class Verify(commands.GroupCog, name="verify", description="verification commands", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # panels have to be re-registered every start or their buttons die with the old process
        self.bot.add_view(VerifyMenu(self, []))

    def menu_message(self, server_config: VerifyConfig) -> PartialMessage | None:
        if server_config.menu_channel_id is None or server_config.menu_message_id is None:
            return None
        return self.bot.get_partial_messageable(server_config.menu_channel_id).get_partial_message(server_config.menu_message_id)

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        guild_id = member.guild.id
        user_id = member.id

        server_config = await database.verify.get_by_id(guild_id)
        
        if server_config is None:
            return
        
        verified = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if verified is None:
            return
        
        try:
            role = await member.guild.fetch_role(server_config.verify_role_id)
            await member.add_roles(role)
        except HTTPException:  # includes NotFound and Forbidden
            logging.warning("Couldn't give role to already verified member.")

    @commands.Cog.listener()
    async def on_member_remove(self, member: Member):
        # someone with a pending manual request left: drop their details and tell the approvers
        server_config = await database.verify.get_by_id(member.guild.id)
        if server_config is None:
            return
        await database.verify.delete_otp_by_id(member.guild.id, member.id)  # an unused code holds their name and email
        pending = await database.verify.get_non_otp_by_id(member.guild.id, member.id)
        if pending is None:
            return
        await database.verify.delete_non_otp_by_id(member.guild.id, member.id)
        channel = member.guild.get_channel(server_config.approval_channel_id)
        if not isinstance(channel, Messageable):
            logging.warning(f"Approval channel missing, couldn't log {member.id} leaving")
            return
        embed = Embed(title=f"{member.name} -> LEFT SERVER",
                      description=f"<@{member.id}> left while their verification request was pending."
                      "\nTheir request and details have been deleted, they'll need to apply again if they rejoin.")
        embed.add_field(name="Full Name:", value=pending.name)
        try:
            await channel.send(embed=embed)
        except (Forbidden, HTTPException):
            logging.warning(f"Couldn't log {member.id} leaving in the approval channel")

    @app_commands.command(name="setup", description="Setup verification for this server",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(
        verified_role="Role to be given once a user becomes verified.",
        approval_channel="Channel for non UNSW verification requests to be sent to."
    )
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def setup(self, interaction: Interaction, verified_role : Role, approval_channel: TextChannel):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        # this role is handed out by the bot, which antinuke trusts
        assert isinstance(interaction.user, Member) and interaction.guild is not None
        if verified_role.permissions.value & DANGEROUS_PERMISSIONS.value:
            await interaction.followup.send(embed=error_embed("The verified role can't have admin or moderation permissions."))
            return
        if not verified_role.is_assignable():
            await interaction.followup.send(embed=error_embed("I can't give that role, it must be below my highest role."))
            return
        if verified_role >= interaction.user.top_role and interaction.user != interaction.guild.owner:
            await interaction.followup.send(embed=error_embed("You can only use a role below your highest role."))
            return

        guild_id = interaction.guild_id
        verified_role_id = verified_role.id
        approval_channel_id = approval_channel.id

        await database.verify.set_settings(guild_id, verified_role_id, approval_channel_id)

        await interaction.followup.send(embed=success_embed("Setup completed for verify."))

    @app_commands.command(name="menu", description="Post the verification menu in a channel, moving it if it's already posted.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(channel="Channel to post the menu in.")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def menu(self, interaction: Interaction, channel: TextChannel):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction)) is None:
            return

        embed = Embed(title="Verify", description="Press a button to verify, only you will see the replies."
                      " Greyed out options are turned off on this server.")
        try:
            message = await channel.send(embed=embed, view=VerifyMenu(self, server_config.disabled_methods))
        except HTTPException:  # includes NotFound and Forbidden
            await interaction.followup.send(embed=error_embed("I can't post in that channel, check my permissions."))
            return

        old_message = self.menu_message(server_config)
        await database.verify.set_menu(interaction.guild_id, channel.id, message.id)
        if old_message is not None:
            try:
                await old_message.delete()
            except HTTPException:  # includes NotFound and Forbidden
                logging.warning("Couldn't delete the old verify menu")

        await interaction.followup.send(embed=success_embed(f"Menu posted in {channel.mention}."))

    @app_commands.command(name="method", description="Turn a verification method on or off.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(method="Verification method to change.", enabled="Whether members can use it.")
    @app_commands.choices(method=[app_commands.Choice(name=label, value=key) for key, label in METHODS.items()])
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def set_method(self, interaction: Interaction, method: str, enabled: bool):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if await require_verify(interaction) is None:
            return

        await database.verify.set_method_enabled(interaction.guild_id, method, enabled)
        status = f"{METHODS[method]} is now {'on' if enabled else 'off'}"

        server_config = await database.verify.get_by_id(interaction.guild_id)
        assert server_config is not None
        if (message := self.menu_message(server_config)) is not None:
            try:
                await message.edit(view=VerifyMenu(self, server_config.disabled_methods))
            except HTTPException:  # includes NotFound and Forbidden
                await interaction.followup.send(embed=error_embed(
                    f"{status}, but I couldn't update the menu. Run `/verify menu` to post it again."))
                return

        await interaction.followup.send(embed=success_embed(f"{status}."))

    @app_commands.command(name="unsw_email", description="Verify your UNSW account for this server via email.")
    @app_commands.checks.cooldown(1, 60, key=lambda i: i.user.id)  # each use can send an email to any UNSW address
    @app_commands.guild_only()
    async def unsw_email(self, interaction : Interaction):
        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        user_id = interaction.user.id
        server_config = await database.verify.get_by_id(guild_id)
        if server_config is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup verification first (run `/verify setup`)"),
                ephemeral=True
            )
            return

        if await method_disabled(interaction, server_config, "unsw_email"):
            return

        existing_non_otp = await database.verify.get_non_otp_by_id(
            guild_id,
            user_id
        )

        if existing_non_otp is not None:
            await interaction.response.send_message(
                embed=error_embed(ALREADY_REQUESTED),
                ephemeral=True
            )
            return

        verified = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if verified is not None:
            await interaction.response.send_message(
                embed=error_embed("You are already verified on this server!"),
                ephemeral=True
            )
            return

        await interaction.response.send_modal(UNSWForm())
    
    @app_commands.command(name="unsw_rubric", description="Verify your UNSW account for this server via your membership ID and phone number on rubric.")
    @app_commands.describe(membership_id="Membership ID from rubric.", phone_number="Phone number on your rubric membership.")
    @app_commands.checks.cooldown(3, 60, key=lambda i: i.user.id)  # slows guessing other people's details
    @app_commands.guild_only()
    async def unsw_rubric(self, interaction : Interaction, membership_id: str, phone_number: str):
        assert interaction.guild is not None
        assert interaction.guild_id is not None
        if not interaction.response.is_done():  # the menu's form has already deferred
            await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        if (server_config := await require_verify(interaction)) is None:
            return

        if await method_disabled(interaction, server_config, "unsw_rubric"):
            return

        verified = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if verified is not None:
            await interaction.followup.send(
                embed=error_embed("You are already verified on this server!")
            )
            return
        
        rubric = await database.rubrics.get_by_id(guild_id)
        if rubric is None:
            await interaction.followup.send(embed=error_embed("Please setup rubric first (CONTACT AN ADMIN)"))
            return
        
        phone = Verify.__normalise_phone_number(phone_number)
        if not phone:
            await interaction.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP))
            return

        # a membership id alone can be shared or guessed, the phone number proves it's theirs
        membership = await Verify.__find_membership(
            guild_id, rubric, lambda m: (m.membership_id == membership_id.strip()
                                         and Verify.__normalise_phone_number(m.phone_number) == phone))

        if membership is None:
            await interaction.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP))
            return

        await Verify.__verify_rubric_membership(interaction, server_config, membership)

    @app_commands.command(name="unsw_zid", description="Verify your UNSW account for this server via your zID and phone number on rubric.")
    @app_commands.checks.cooldown(3, 60, key=lambda i: i.user.id)  # slows guessing other people's details
    @app_commands.guild_only()
    async def unsw_zid(self, interaction : Interaction):
        assert interaction.guild_id is not None
        guild_id = interaction.guild_id

        server_config = await database.verify.get_by_id(guild_id)
        if server_config is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup verification first (run `/verify setup`)"), ephemeral=True)
            return

        if await method_disabled(interaction, server_config, "unsw_zid"):
            return

        if await database.verify.get_verified_user_by_id(guild_id, interaction.user.id) is not None:
            await interaction.response.send_message(
                embed=error_embed("You are already verified on this server!"), ephemeral=True)
            return

        rubric = await database.rubrics.get_by_id(guild_id)
        if rubric is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup rubric first (CONTACT AN ADMIN)"), ephemeral=True)
            return

        form = UNSWZidForm()
        await interaction.response.send_modal(form)
        if await form.wait() or form.submit_interaction is None:
            return

        submit = form.submit_interaction
        interaction.extras["submit_interaction"] = submit  # lets the menu's on_error clear the spinner
        zid = form.zid.value.strip().lower()
        phone_number = Verify.__normalise_phone_number(form.phone_number_value)

        if not ZID_REGEX.match(zid):
            await submit.followup.send(embed=error_embed("Invalid zID, it should look like `z1234567`."), ephemeral=True)
            return

        if not phone_number:
            await submit.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP), ephemeral=True)
            return

        # zid is the prefix of the membership's UNSW email, e.g. z1234567@ad.unsw.edu.au,
        # phone number is cross checked so a zid alone can't be used to verify as someone else
        membership = await Verify.__find_membership(
            guild_id, rubric,
            lambda m: (m.email.lower().split("@")[0] == zid and bool(UNSW_EMAIL_REGEX.match(m.email.lower()))
                       and Verify.__normalise_phone_number(m.phone_number) == phone_number))

        if membership is None:
            # same error for both cases, to not leak which zids have memberships
            await submit.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP), ephemeral=True)
            return

        await Verify.__verify_rubric_membership(submit, server_config, membership)

    @staticmethod
    async def __find_membership(guild_id: int, rubric: RubricConfig,
                                matches: Callable[[CachedMembership], bool]) -> CachedMembership | None:
        # saved list first, rubric only on a miss (e.g. new member) or once it's a day old
        cache = await database.membership_cache.get_by_id(guild_id)
        if cache is not None and cache.age_seconds < MEMBERSHIP_CACHE_MAX_AGE:
            found = next(filter(matches, cache.memberships), None)
            # a just-fetched list won't have changed, don't let repeated misses hammer rubric
            if found is not None or cache.age_seconds < MEMBERSHIP_REFETCH_MIN_AGE:
                return found

        try:
            memberships = await fetch_memberships(rubric.session_id, rubric.society_id)
        except (RubricAPIError, KeyError, ValueError, aiohttp.ClientError, TimeoutError):
            logging.warning(f"Couldn't fetch rubric memberships for {guild_id}, using saved list")
            return next(filter(matches, cache.memberships), None) if cache else None

        # model_construct: values are plaintext, validating would try to decrypt them
        cache = MembershipCache(_id=guild_id, fetched_at=datetime.now(timezone.utc), memberships=[
            CachedMembership.model_construct(membership_id=str(m.membership_id), full_name=m.full_name,
                                             email=m.email, phone_number=m.phone_number or "")
            for m in memberships])
        await database.membership_cache.update_by_id(guild_id, cache, upsert=True)
        return next(filter(matches, cache.memberships), None)

    @staticmethod
    def __normalise_phone_number(phone_number: str) -> str:
        """ Strips formatting and country code, e.g. `+61 412 345 678` and `0412345678` -> `412345678` """
        digits = re.sub(r"\D", "", phone_number)
        return digits.removeprefix("61").lstrip("0")

    @staticmethod
    async def __verify_rubric_membership(interaction: Interaction, server_config: VerifyConfig,
                                         membership: CachedMembership):
        """ Verifies the user with the given rubric membership, assumes interaction is deferred """
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)

        email = membership.email.lower()
        if not UNSW_EMAIL_REGEX.match(email):
            await interaction.followup.send(embed=error_embed(
                "Your membership wasn't created with a UNSW account."))
            return

        # edge case, someone using used membership
        if await database.verify.get_verified_user_by_email(interaction.guild.id, email) is not None:
            await interaction.followup.send(embed=error_embed(
                "There is already a verified user with this UNSW email."))
            return

        await database.verify.insert_verified_user(interaction.guild.id,
            VerifiedUser(user_id=interaction.user.id, name=membership.full_name, email=email))

        try:
            role = await interaction.guild.fetch_role(server_config.verify_role_id)
            await interaction.user.add_roles(role)
        except HTTPException:  # includes NotFound and Forbidden
            await interaction.followup.send(embed=error_embed(
                "You have been verified; however, the verified role doesn't exist,"
                " or this bot doesn't have sufficient permissions. (CONTACT AN ADMIN)"
            ))
            return

        await interaction.followup.send(embed=success_embed(
            "You have been verified."
        ))
    
    @app_commands.command(name="nonunsw", description="Verify your account if you are not from UNSW.")
    @app_commands.guild_only()
    async def nonunsw(self, interaction: Interaction):
        assert interaction.guild is not None
        guild_id = interaction.guild.id
        user_id = interaction.user.id
        server_config = await database.verify.get_by_id(guild_id)
        if server_config is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup verification first (run `/verify setup`)"),
                ephemeral=True
            )
            return

        if await method_disabled(interaction, server_config, "nonunsw"):
            return

        existing_non_otp = await database.verify.get_non_otp_by_id(
            guild_id,
            user_id
        )

        if existing_non_otp is not None:
            await interaction.response.send_message(
                embed=error_embed(ALREADY_REQUESTED),
                ephemeral=True
            )
            return

        verified = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if verified is not None:
            await interaction.response.send_message(
                embed=error_embed("You are already verified on this server!"),
                ephemeral=True
            )
            return

        await interaction.response.send_modal(NonUNSWForm())
    
    @app_commands.command(name="nonunsw_accept", 
                          description="Accept non unsw member into server.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(user="User who requested to verify.")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def nonunsw_accept(self, interaction: Interaction, user: User):
        # using User since member can leave guild

        assert interaction.guild is not None
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if (server_config := await require_verify(interaction)) is None:
            return
        
        user_id = user.id

        non_otp = await database.verify.get_non_otp_by_id(guild_id, user_id)

        if non_otp is None:
            await interaction.followup.send(
                embed=error_embed("User doesn't have associated OTP")
            )
            return
        await database.verify.delete_non_otp_by_id(guild_id, user_id)

        # they may have verified through rubric, or the email been taken, since applying
        if (await database.verify.get_verified_user_by_id(guild_id, user_id)
                or await database.verify.get_verified_user_by_email(guild_id, non_otp.email)):
            await interaction.followup.send(embed=error_embed("This user or their email is already verified."))
            return
        
        await database.verify.insert_verified_user(guild_id,
                VerifiedUser(user_id=user_id, name=non_otp.name,
                             email=non_otp.email))

        try:
            channel = await interaction.guild.fetch_channel(server_config.approval_channel_id)
            embed = Embed(
                title=f"{user.name} -> User Verified",
                description=f"Name: {non_otp.name}\nEmail: {non_otp.email}",
            )
            if isinstance(channel, Messageable):
                await channel.send(embed=embed)
        except HTTPException:  # includes NotFound and Forbidden
            await interaction.followup.send(embed=error_embed(
                "User verified; however, the approval channel doesn't exist,"
                " or this bot doesn't have sufficient permissions."
            ))
        
        try:
            role = await interaction.guild.fetch_role(server_config.verify_role_id)
        except NotFound:
            await interaction.followup.send(embed=error_embed(
                "User verified; however, the verified role doesn't exist,"
                " or this bot doesn't have sufficient permissions."
            ))
            return

        try:
            member = await interaction.guild.fetch_member(user_id)
            await member.add_roles(role)
        except NotFound:
            await interaction.followup.send(embed=success_embed(
                "User verified; however, they have left the server :("
            ))
            return
        except HTTPException:
            await interaction.followup.send(embed=error_embed(
                "User verified; however, I couldn't give them the verified role, check my role position."
            ))
            return

        await interaction.followup.send(embed=success_embed(
            "User Verified!"
        ))
        try:
            await member.send(f"Your verification request for {interaction.guild.name} has been accepted.")
        except HTTPException:
            logging.warning("Couldn't DM user about accepted verification request.")
    
    @app_commands.command(name="nonunsw_decline", 
                          description="Decline non unsw member into server.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(user="User who requested to verify.")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def nonunsw_decline(self, interaction: Interaction, user: User):
        assert interaction.guild is not None
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if (server_config := await require_verify(interaction)) is None:
            return
        
        user_id = user.id
        
        deleted = await database.verify.delete_non_otp_by_id(guild_id, user_id)
        if not deleted:
            await interaction.followup.send(
                embed=error_embed("User doesn't have an associated verification request."),
            )
            return
        
        try:
            channel = await interaction.guild.fetch_channel(server_config.approval_channel_id)
            embed = Embed(
                title=f"{user.name} -> User Declined"
            )
            if isinstance(channel, Messageable):
                await channel.send(embed=embed)
        except HTTPException:  # includes NotFound and Forbidden
            await interaction.followup.send(embed=error_embed(
                "User declined; however, the approval channel doesn't exist,"
                " or this bot doesn't have sufficient permissions."
            ))
        
        try:
            member = await interaction.guild.fetch_member(user_id)
            await member.send(f"Your verification request for {interaction.guild.name} has been declined.")
        except (NotFound, Forbidden, HTTPException):
            logging.warning("Couldn't DM user about declined verification request.")
        
        await interaction.followup.send(embed=success_embed("Declined membership."))

    @app_commands.command(name="nonunsw_list",
                          description="List all verification requests for unsw members.",
                          extras={"permission": Permission.VERIFY})
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def nonunsw_list(self, interaction: Interaction):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction)) is None:
            return

        view = await PaginationView.create(
            interaction, Verify.page_generator(interaction, list(server_config.non_otp)), title="Verification Requests", description="Verification Requests for NON-UNSW users", ephemeral=True)
        await view.wait()

    @app_commands.command(name="nonunsw_cancel" , description="Cancel verification request for non unsw members.")
    @app_commands.guild_only()
    async def nonunsw_cancel(self, interaction: Interaction):
        assert interaction.guild_id is not None
        # without thinking, a button's defer ignores ephemeral and the replies are public
        await interaction.response.defer(ephemeral=True, thinking=True)

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        if (server_config := await require_verify(interaction)) is None:
            return

        deleted = await database.verify.delete_non_otp_by_id(guild_id, user_id)
        if not deleted:
            await interaction.followup.send(
                embed=error_embed("You don't have an associated verification request.")
            )
        else:
            await interaction.followup.send(
                embed=success_embed("Successfully cancelled verification request.")
            )

            try:
                channel = await interaction.client.fetch_channel(server_config.approval_channel_id)
                embed = Embed(title=f"{interaction.user.name} -> VERIFY REQUEST CANCELLED")

                if isinstance(channel, Messageable):
                    await channel.send(embed=embed)
            except HTTPException:  # includes NotFound and Forbidden
                await interaction.followup.send(
                    embed=error_embed("Approval channel doesn't exist or I can't post there (please contact an admin!)"),
                    ephemeral=True
                )
    
    @app_commands.command(name="verified_list", description="List all verified members.",
                          extras={"permission": Permission.VERIFY})
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def verified_list(self, interaction: Interaction):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction)) is None:
            return

        view = await PaginationView.create(interaction, Verify.page_generator(interaction, server_config.verified_users), title="Verified Users", ephemeral=True)
        await view.wait()
    
    @app_commands.command(name="search",
                          description="Search for someone's verification status.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(user="User to search for.", name="Name of user.", email="Email of user.")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def search(self, interaction: Interaction, user: User | None = None, name: str | None = None, email: str | None = None):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if await require_verify(interaction) is None:
            return
        
        if user is None and name is None and email is None:
            await interaction.followup.send(
                embed=error_embed("Please provide either a user, name, or email"))
            return
        
        if sum([bool(x) for x in (user, name, email) if x is not None ]) > 1:
            await interaction.followup.send(
                embed=error_embed("Please only provide one of user, name, or email"))
            return
        
        verified_user : VerifiedUser | None
        if user is not None:
            verified_user = await database.verify.get_verified_user_by_id(guild_id, user.id)
        elif name is not None:
            # todo: pagination for multiple names? rn its a limitation if there r two of same name
            name = name.strip()
            verified_user = await database.verify.get_verified_user_by_name(guild_id, name)
        else:
            assert email is not None
            email = email.strip().lower()
            verified_user = await database.verify.get_verified_user_by_email(guild_id, email)
        
        if verified_user is None:
            await interaction.followup.send(embed=error_embed("User isn't verified"))
        else:
            if user is None:
                user = await interaction.client.fetch_user(verified_user.user_id)
            
            embed = Embed(
                title="Verification Details",
                description=f"Discord: {user.name}\nName: {verified_user.name}\nEmail: {verified_user.email}"
            )

            await interaction.followup.send(embed=embed)
            
    
    @app_commands.command(name="remove_verified",
                          description="Remove someone's verification.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(user="User to remove")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def remove_verified(self, interaction: Interaction, user: User):
        assert interaction.guild_id is not None
        await interaction.response.defer()

        guild_id = interaction.guild_id

        if await require_verify(interaction) is None:
            return
        
        if await database.verify.delete_verified_user(guild_id, user.id):
            await interaction.followup.send(
                embed=success_embed("User has been removed. (Role hasn't been removed, you need to do this manually)"))
        else:
            await interaction.followup.send(embed=error_embed("User isn't verified"))

    @app_commands.command(name="add_verified", description="Make someone verified.",
                          extras={"permission": Permission.VERIFY})
    @app_commands.describe(user="User to make verified.", name="Name of user.", email="Email of user.")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def add_verified(self, interaction: Interaction, user: User, name: str | None = None, email: str | None = None):
        assert interaction.guild is not None
        assert interaction.guild_id is not None
        await interaction.response.defer()

        guild_id = interaction.guild_id
        
        if (server_config := await require_verify(interaction)) is None:
            return
        
        user_id = user.id
        
        verified_user = await database.verify.get_verified_user_by_id(guild_id, user_id)
        
        name = name.strip() if name is not None else "UNKNOWN (was added manually)"
        email = email.strip().lower() if email is not None else "UNKNOWN (was added manually)"
        
        if verified_user is not None:
            await interaction.followup.send(embed=error_embed("User is already verified."))
        else:
            await database.verify.insert_verified_user(guild_id, 
                    VerifiedUser(user_id=user_id, name=name,
                                 email=email))
            try:
                member = await interaction.guild.fetch_member(user.id)
                
                # cbf having another try except
                role = await interaction.guild.fetch_role(server_config.verify_role_id)

                await member.add_roles(role)
                await interaction.followup.send(embed=success_embed("User is now verified."))
            except HTTPException:  # includes NotFound and Forbidden
                await interaction.followup.send(
                    embed=error_embed("User is now verified. **BUT** the role couldn't be added to them :(.\n"
                                      " This means the role doesn't exist, they aren't in this server, or it's above my role."))
    
    @app_commands.command(name="import_verified",
                          description = "Import verified users from given CSV file.",
                          extras={"permission" : Permission.VERIFY})
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    @app_commands.describe(csv_file="CSV file you want to use.")
    async def import_verified(self, interaction: Interaction, csv_file : Attachment):
        assert interaction.guild is not None
        await interaction.response.defer()
        
        if await require_verify(interaction) is None:
            return

        if csv_file.content_type is None or not csv_file.content_type.startswith("text/csv"):
            await interaction.followup.send(embed=error_embed("File must be a CSV file."))
            return
        
        try:
            df = pd.read_csv(io.BytesIO(await csv_file.read()))
        except ParserError:
            await interaction.followup.send(embed=error_embed("Poorly formatted CSV file."))
            return
        except EmptyDataError:
            await interaction.followup.send(embed=error_embed("CSV file has no data."))
            return
        
        if set(df.columns) != {"user_id", "name", "email"}:
            await interaction.followup.send(embed=error_embed("CSV file only have user_id, name, and email as columns."))
            return

        # blank cells would otherwise be saved as the text "nan"
        if df.isna().any(axis=None):
            await interaction.followup.send(embed=error_embed("CSV file has blank cells."))
            return

        if not pd.api.types.is_integer_dtype(df["user_id"].dtype):
            await interaction.followup.send(embed=error_embed("user_id must be an integer."))
            return
        
        if not pd.api.types.is_string_dtype(df["name"].dtype):
            await interaction.followup.send(embed=error_embed("name must be a string."))
            return
        
        if not pd.api.types.is_string_dtype(df["email"].dtype):
            await interaction.followup.send(embed=error_embed("email must be a string."))
            return
        
        to_add : list[VerifiedUser] = []
        for row in df.to_dict("records"):
            to_add.append(VerifiedUser(user_id=int(row["user_id"]),
                                       name=str(row["name"]),
                                       email=str(row["email"]).lower()))
        
        await database.verify.bulk_insert_verified_user(interaction.guild.id, to_add)
        await interaction.followup.send(embed=success_embed("Users in CSV file have been added."
                                                            "\n**NOTE:** Users with conflicting user ID have not been added."))
    
    @app_commands.command(name="export_verified",
                          description = "Export verified users to CSV file.",
                          extras={"permission" : Permission.VERIFY})
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def export_verified(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        
        if (server_config := await require_verify(interaction)) is None:
            return
        
        csv_data : dict[str, list[int | str]] = defaultdict(list)
        
        for user in server_config.verified_users:
            csv_data["user_id"].append(user.user_id)
            # names are user-chosen, and Excel runs cells that look like formulas
            csv_data["name"].append(f"'{user.name}" if user.name[:1] in ("=", "+", "-", "@") else user.name)
            csv_data["email"].append(f"'{user.email}" if user.email[:1] in ("=", "+", "-", "@") else user.email)
        
        df = pd.DataFrame(csv_data)
        buffer = io.BytesIO()
        df.to_csv(buffer, index=False)
        buffer.seek(0)
        await interaction.followup.send(
            embed=success_embed("Successfully exported data to CSV file."),
            file=File(buffer, "export_verified.csv")
        )
    
    @staticmethod
    async def page_generator(interaction: Interaction, users: list[VerifiedUser]) -> PageGenerator:
        assert interaction.guild is not None
        for user in users:
            member = interaction.guild.get_member(user.user_id)
            yield Page(
                f"{user.name}",
                f"Discord: {member.name if member is not None else '(LEFT) ' + str(user.user_id)}\nEmail: {user.email}"
            )


async def setup(bot : commands.Bot):
    await bot.add_cog(Verify(bot))
