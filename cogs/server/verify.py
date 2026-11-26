from discord.ext import commands
from utils.categories import SERVER
from discord import (
    app_commands,
    Interaction,
    Role,
    TextChannel,
    Embed,
    User,
    Member,
    Attachment,
    File,
    HTTPException,
    ButtonStyle,
    PartialMessage
)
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
from utils.embeds import error_embed, success_embed, dm_quietly
from views.portal import ConfirmView
from utils.society.rubric import fetch_memberships, RubricAPIError
from database.rubric import RubricConfig, CachedMembership, MembershipCache
from datetime import datetime, timezone
from typing import Any, Callable
from utils.email import UNSW_EMAIL_REGEX, ZID_REGEX
from utils.permissions import has_permission
from utils.server.antinuke import DANGEROUS_PERMISSIONS

from modals.verify import NonUNSWForm, UNSWForm, UNSWRubricForm, UNSWZidForm
from modals.verify.common import NOT_SET_UP, grant_verified, post_approval

from views.pagination import PageGenerator, PaginationView, Page

MEMBERSHIP_CACHE_MAX_AGE = 24 * 60 * 60
MEMBERSHIP_REFETCH_MIN_AGE = 60

async def require_verify(interaction: Interaction, users: bool = False) -> VerifyConfig | None:
    # NOTE: users decrypts every verified user and pending request, only ask for it when those lists are used
    assert interaction.guild_id is not None
    server_config = await (database.verify.get_by_id if users else database.verify.get_settings)(interaction.guild_id)
    if server_config is None:
        await interaction.followup.send(embed=error_embed(NOT_SET_UP))
    return server_config


MANUAL = "UNKNOWN (was added manually)"
NO_MATCHING_MEMBERSHIP = ("no rubric membership matches those details."
                          " if your rubric account has no phone number, use `/verify unsw_email` instead")

# keys are the command names on Verify
METHODS = {
    "unsw_email": "UNSW email",
    "nonunsw": "non-UNSW",
    "unsw_rubric": "Rubric (membership ID)",
    "unsw_zid": "Rubric (zID + phone)",
}
CANCEL_LABEL = "cancel non-UNSW request"
ALREADY_REQUESTED = f"you already signed up as non-UNSW, press **{CANCEL_LABEL}** on the verify menu to cancel it"


async def precheck(interaction: Interaction, method: str) -> VerifyConfig | None:
    """Checks the user can use method before asking for their details, replies and returns None if not"""
    assert interaction.guild_id is not None
    guild_id, user_id = interaction.guild_id, interaction.user.id
    server_config = await database.verify.get_settings(guild_id)
    if server_config is None:
        error = NOT_SET_UP
    elif method in server_config.disabled_methods:
        error = "this verification method is off here"
    # rubric methods verify straight away, which drops a pending request anyway
    elif method in ("unsw_email", "nonunsw") and await database.verify.get_non_otp_by_id(guild_id, user_id) is not None:
        error = ALREADY_REQUESTED
    elif await database.verify.get_verified_user_by_id(guild_id, user_id) is not None:
        error = "you are already verified here"
    else:
        return server_config
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send(embed=error_embed(error), ephemeral=True)
    return None


class VerifyMenu(View):
    """public panel, each button runs the same flow as its slash command and replies privately"""
    def __init__(self, cog: "Verify", disabled_methods: list[str]):
        super().__init__(timeout=None)
        self.cog = cog
        for method, label in METHODS.items():
            off = method in disabled_methods
            item = Button(label=label, style=ButtonStyle.secondary if off else ButtonStyle.primary, disabled=off,
                          custom_id=f"verify:menu:{method}")
            item.callback = partial(self.run, method)
            self.add_item(item)
        cancel = Button(label=CANCEL_LABEL, style=ButtonStyle.danger, custom_id="verify:menu:nonunsw_cancel", row=1,
                        disabled="nonunsw" in disabled_methods)
        cancel.callback = partial(self.run, "nonunsw_cancel")
        self.add_item(cancel)

    async def run(self, method: str, interaction: Interaction):
        command: Any = getattr(self.cog, method)
        try:
            # NOTE: a command's cooldown doesnt run when its called from a button
            for check in command.checks:
                await maybe_coroutine(check, interaction)
        except app_commands.CommandOnCooldown as error:
            await interaction.response.send_message(
                embed=error_embed(f"slow down, wait {error.retry_after:.0f} seconds"), ephemeral=True)
            return

        if method != "unsw_rubric":
            await command.callback(self.cog, interaction)
            return

        # slash command takes these as options, a button has to ask for them
        form = UNSWRubricForm()
        await interaction.response.send_modal(form)
        if await form.wait() or form.submit_interaction is None:
            return
        interaction.extras["submit_interaction"] = form.submit_interaction
        await command.callback(self.cog, form.submit_interaction, form.membership_id.value, form.phone_number.value)

    async def on_error(self, interaction: Interaction, error: Exception, item) -> None:
        logging.error(f"Verify menu button failed: {error!r}", exc_info=error)
        target = interaction.extras.get("submit_interaction", interaction)  # form's spinner needs clearing, not the button
        send = target.followup.send if target.response.is_done() else target.response.send_message
        await send(embed=error_embed("something broke, try again"), ephemeral=True)


class Verify(commands.GroupCog, name="verify", description="verification commands", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # NOTE: panels need re-registering every start or their buttons die w/ the old process
        self.bot.add_view(VerifyMenu(self, []))

    def menu_message(self, server_config: VerifyConfig) -> PartialMessage | None:
        if server_config.menu_channel_id is None or server_config.menu_message_id is None:
            return None
        return self.bot.get_partial_messageable(server_config.menu_channel_id).get_partial_message(server_config.menu_message_id)

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        guild_id = member.guild.id
        user_id = member.id

        server_config = await database.verify.get_settings(guild_id)
        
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
        # someone w/ a pending manual request left, drop their details and tell the approvers
        server_config = await database.verify.get_settings(member.guild.id)
        if server_config is None:
            return
        await database.verify.delete_otp_by_id(member.guild.id, member.id)  # unused code holds their name and email
        pending = await database.verify.get_non_otp_by_id(member.guild.id, member.id)
        if pending is None:
            return
        await database.verify.delete_non_otp_by_id(member.guild.id, member.id)
        embed = Embed(title=f"{member.name} left the server",
                      description=f"<@{member.id}> left with a pending request. the request got deleted")
        embed.add_field(name="full name:", value=pending.name)
        if not await post_approval(self.bot, server_config, embed):
            logging.warning(f"Couldn't log {member.id} leaving in the approval channel")

    @app_commands.command(name="setup", description="set up verification for this server")
    @app_commands.describe(
        verified_role="role people get once they're verified",
        approval_channel="channel where non-UNSW requests go"
    )
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def setup(self, interaction: Interaction, verified_role : Role, approval_channel: TextChannel):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        # this role is given by the bot, which antinuke trusts
        assert isinstance(interaction.user, Member) and interaction.guild is not None
        if verified_role.permissions.value & DANGEROUS_PERMISSIONS.value:
            await interaction.followup.send(embed=error_embed("the verified role can't have admin or mod permissions"))
            return
        if not verified_role.is_assignable():
            await interaction.followup.send(embed=error_embed("can't give that role, it has to be below my highest role"))
            return
        if verified_role >= interaction.user.top_role and interaction.user != interaction.guild.owner:
            await interaction.followup.send(embed=error_embed("you can only use a role below your highest role"))
            return

        guild_id = interaction.guild_id
        verified_role_id = verified_role.id
        approval_channel_id = approval_channel.id

        await database.verify.set_settings(guild_id, verified_role_id, approval_channel_id)

        await interaction.followup.send(embed=success_embed("verification set up"))

    @app_commands.command(name="menu", description="post the verify menu in a channel, moves it if it's already posted")
    @app_commands.describe(channel="channel to post the menu in")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def menu(self, interaction: Interaction, channel: TextChannel):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction)) is None:
            return

        embed = Embed(title="Verify", description="press a button to verify")
        try:
            message = await channel.send(embed=embed, view=VerifyMenu(self, server_config.disabled_methods))
        except HTTPException:  # includes NotFound and Forbidden
            await interaction.followup.send(embed=error_embed("can't post in that channel, check my permissions"))
            return

        old_message = self.menu_message(server_config)
        await database.verify.set_menu(interaction.guild_id, channel.id, message.id)
        if old_message is not None:
            try:
                await old_message.delete()
            except HTTPException:  # includes NotFound and Forbidden
                logging.warning("Couldn't delete the old verify menu")

        await interaction.followup.send(embed=success_embed(f"menu posted in {channel.mention}"))

    @app_commands.command(name="method", description="turn a verification method on or off")
    @app_commands.describe(method="verification method to change", enabled="whether members can use it")
    @app_commands.choices(method=[app_commands.Choice(name=label, value=key) for key, label in METHODS.items()])
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def set_method(self, interaction: Interaction, method: str, enabled: bool):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        clearing = method == "nonunsw" and not enabled
        if (server_config := await require_verify(interaction, users=clearing)) is None:
            return

        pending = server_config.non_otp if clearing else []
        if pending:
            view = ConfirmView(interaction.user.id, "turn off")
            await interaction.followup.send(embed=error_embed(
                f"turning off non-UNSW deletes all {len(pending)} pending non-UNSW requests"), view=view)
            await view.wait()
            if not view.confirmed:
                await interaction.followup.send(embed=error_embed("nothing changed"))
                return

        await database.verify.set_method_enabled(interaction.guild_id, method, enabled)
        status = f"{METHODS[method]} is {'on' if enabled else 'off'} now"
        if pending:
            await database.verify.delete_all_non_otp(interaction.guild_id)
            status += f", deleted {len(pending)} pending requests"
            assert interaction.guild is not None
            for request in pending:
                if (member := interaction.guild.get_member(request.user_id)) is not None:
                    await dm_quietly(member, error_embed(
                        f"your non-UNSW verification request for {interaction.guild.name} got removed,"
                        " non-UNSW verification is off now"))
            if not await post_approval(self.bot, server_config, Embed(
                    title=f"non-UNSW turned off, {len(pending)} pending requests deleted")):
                logging.warning("Couldn't log cleared non-UNSW requests in the approval channel")

        server_config = await database.verify.get_settings(interaction.guild_id)
        assert server_config is not None
        if (message := self.menu_message(server_config)) is not None:
            try:
                await message.edit(view=VerifyMenu(self, server_config.disabled_methods))
            except HTTPException:  # includes NotFound and Forbidden
                await interaction.followup.send(embed=error_embed(
                    f"{status}, but couldn't update the menu. run `/verify menu` to post it again"))
                return

        await interaction.followup.send(embed=success_embed(status))

    @app_commands.command(name="unsw_email", description="verify your UNSW account by email")
    @app_commands.checks.cooldown(1, 60, key=lambda i: i.user.id)  # each use can send an email to any UNSW address
    @app_commands.guild_only()
    async def unsw_email(self, interaction : Interaction):
        if await precheck(interaction, "unsw_email") is not None:
            await interaction.response.send_modal(UNSWForm())
    
    @app_commands.command(name="unsw_rubric", description="verify with your Rubric membership ID and phone number")
    @app_commands.describe(membership_id="membership ID from rubric", phone_number="phone number on your rubric membership")
    @app_commands.checks.cooldown(3, 60, key=lambda i: i.user.id)  # slows guessing other people's details
    @app_commands.guild_only()
    async def unsw_rubric(self, interaction : Interaction, membership_id: str, phone_number: str):
        assert interaction.guild is not None
        assert interaction.guild_id is not None
        if not interaction.response.is_done():  # menu's form already deferred
            await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if (server_config := await precheck(interaction, "unsw_rubric")) is None:
            return
        
        rubric = await database.rubrics.get_by_id(guild_id)
        if rubric is None:
            await interaction.followup.send(embed=error_embed("rubric isn't set up, ask an admin"))
            return
        
        phone = Verify.__normalise_phone_number(phone_number)
        if not phone:
            await interaction.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP))
            return

        # membership id alone can be shared or guessed, phone number proves its theirs
        membership = await Verify.__find_membership(
            guild_id, rubric, lambda m: (m.membership_id == membership_id.strip()
                                         and Verify.__normalise_phone_number(m.phone_number) == phone))

        if membership is None:
            await interaction.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP))
            return

        await Verify.__verify_rubric_membership(interaction, server_config, membership)

    @app_commands.command(name="unsw_zid", description="verify with your zID and the phone number on Rubric")
    @app_commands.checks.cooldown(3, 60, key=lambda i: i.user.id)  # slows guessing other people's details
    @app_commands.guild_only()
    async def unsw_zid(self, interaction : Interaction):
        assert interaction.guild_id is not None
        guild_id = interaction.guild_id

        if (server_config := await precheck(interaction, "unsw_zid")) is None:
            return

        rubric = await database.rubrics.get_by_id(guild_id)
        if rubric is None:
            await interaction.response.send_message(
                embed=error_embed("rubric isn't set up, ask an admin"), ephemeral=True)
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
            await submit.followup.send(embed=error_embed("that's not a zID, should look like `z1234567`"), ephemeral=True)
            return

        if not phone_number:
            await submit.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP), ephemeral=True)
            return

        # zid is the prefix of the membership's UNSW email, e.g. z1234567@ad.unsw.edu.au,
        # phone number cross checked so a zid alone cant be used to verify as someone else
        membership = await Verify.__find_membership(
            guild_id, rubric,
            lambda m: (m.email.lower().split("@")[0] == zid and bool(UNSW_EMAIL_REGEX.match(m.email.lower()))
                       and Verify.__normalise_phone_number(m.phone_number) == phone_number))

        if membership is None:
            # same error for both so we dont leak which zids have memberships
            await submit.followup.send(embed=error_embed(NO_MATCHING_MEMBERSHIP), ephemeral=True)
            return

        await Verify.__verify_rubric_membership(submit, server_config, membership)

    @staticmethod
    async def __find_membership(guild_id: int, rubric: RubricConfig,
                                matches: Callable[[CachedMembership], bool]) -> CachedMembership | None:
        # saved list first, rubric only on a miss (e.g. new member) or once its a day old
        cache = await database.membership_cache.get_by_id(guild_id)
        if cache is not None and cache.age_seconds < MEMBERSHIP_CACHE_MAX_AGE:
            found = next(filter(matches, cache.memberships), None)
            # just fetched list wont have changed, dont let repeated misses hammer rubric
            if found is not None or cache.age_seconds < MEMBERSHIP_REFETCH_MIN_AGE:
                return found

        try:
            memberships = await fetch_memberships(rubric.session_id, rubric.society_id)
        except (RubricAPIError, KeyError, ValueError, aiohttp.ClientError, TimeoutError):
            logging.warning(f"Couldn't fetch rubric memberships for {guild_id}, using saved list")
            return next(filter(matches, cache.memberships), None) if cache else None

        # model_construct since values are plaintext, validating would try to decrypt them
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

        email = membership.email.lower()
        if not UNSW_EMAIL_REGEX.match(email):
            await interaction.followup.send(embed=error_embed(
                "your membership wasn't made with a UNSW account"))
            return

        # edge case, someone using used membership
        if await database.verify.get_verified_user_by_email(interaction.guild.id, email) is not None:
            await interaction.followup.send(embed=error_embed(
                "someone's already verified with this UNSW email"))
            return

        await grant_verified(interaction, server_config,
                             VerifiedUser(user_id=interaction.user.id, name=membership.full_name, email=email),
                             "you are verified", "you are verified, but i couldn't give you the role, ask an admin")

    @app_commands.command(name="nonunsw", description="verify if you are not from UNSW")
    @app_commands.guild_only()
    async def nonunsw(self, interaction: Interaction):
        if await precheck(interaction, "nonunsw") is not None:
            await interaction.response.send_modal(NonUNSWForm())
    
    @app_commands.command(name="nonunsw_accept", 
                          description="accept a non-UNSW request")
    @app_commands.describe(user="who asked to verify")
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
                embed=error_embed("they don't have a pending request")
            )
            return
        await database.verify.delete_non_otp_by_id(guild_id, user_id)

        # they may have verified through rubric, or the email got taken, since applying
        if (await database.verify.get_verified_user_by_id(guild_id, user_id)
                or await database.verify.get_verified_user_by_email(guild_id, non_otp.email)):
            await interaction.followup.send(embed=error_embed("they or their email are already verified"))
            return
        
        embed = (Embed(title=f"{user.name} verified").add_field(name="name", value=non_otp.name)
                 .add_field(name="email", value=non_otp.email))
        if not await post_approval(interaction.client, server_config, embed):
            await interaction.followup.send(embed=error_embed(
                "verified them, but the approval channel is gone"
                " or i can't post there"
            ))

        member = await grant_verified(interaction, server_config,
                                      VerifiedUser(user_id=user_id, name=non_otp.name, email=non_otp.email), "verified them",
                                      "verified, but couldn't give them the verified role."
                                      " it might be missing or above mine, or they left")
        if member is None:
            return
        try:
            await member.send(f"your verification request for {interaction.guild.name} got accepted")
        except HTTPException:
            logging.warning("Couldn't DM user about accepted verification request.")
    
    @app_commands.command(name="nonunsw_decline", 
                          description="decline a non-UNSW request")
    @app_commands.describe(user="who asked to verify")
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
                embed=error_embed("they don't have a pending request"),
            )
            return
        
        if not await post_approval(interaction.client, server_config, Embed(title=f"{user.name} declined")):
            await interaction.followup.send(embed=error_embed(
                "declined them, but the approval channel is gone"
                " or i can't post there"
            ))
        
        try:
            member = await interaction.guild.fetch_member(user_id)
            await member.send(f"your verification request for {interaction.guild.name} got declined")
        except HTTPException:  # includes NotFound and Forbidden
            logging.warning("Couldn't DM user about declined verification request.")
        
        await interaction.followup.send(embed=success_embed("declined"))

    @app_commands.command(name="nonunsw_list",
                          description="list pending non-UNSW requests")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def nonunsw_list(self, interaction: Interaction):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction, users=True)) is None:
            return

        view = await PaginationView.create(
            interaction, Verify.page_generator(interaction, list(server_config.non_otp)), title="Verification requests", description="pending non-UNSW requests", ephemeral=True)
        await view.wait()

    @app_commands.command(name="nonunsw_cancel" , description="cancel your non-UNSW request")
    @app_commands.guild_only()
    async def nonunsw_cancel(self, interaction: Interaction):
        assert interaction.guild_id is not None
        # NOTE: without thinking, a button's defer ignores ephemeral and replies are public
        await interaction.response.defer(ephemeral=True, thinking=True)

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        if (server_config := await require_verify(interaction)) is None:
            return

        deleted = await database.verify.delete_non_otp_by_id(guild_id, user_id)
        if not deleted:
            await interaction.followup.send(
                embed=error_embed("you don't have a pending request")
            )
        else:
            await interaction.followup.send(
                embed=success_embed("request cancelled")
            )

            embed = Embed(title=f"{interaction.user.name} cancelled their verify request")
            if not await post_approval(interaction.client, server_config, embed):
                await interaction.followup.send(
                    embed=error_embed("the approval channel is gone or i can't post there, tell an admin"),
                    ephemeral=True
                )
    
    @app_commands.command(name="verified_list", description="list verified members")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def verified_list(self, interaction: Interaction):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        if (server_config := await require_verify(interaction, users=True)) is None:
            return

        view = await PaginationView.create(interaction, Verify.page_generator(interaction, server_config.verified_users), title="Verified users", ephemeral=True)
        await view.wait()
    
    @app_commands.command(name="search",
                          description="look up someone's verification")
    @app_commands.describe(user="user to look up", name="their name", email="their email")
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
                embed=error_embed("give a user, name or email"))
            return
        
        if sum([bool(x) for x in (user, name, email) if x is not None ]) > 1:
            await interaction.followup.send(
                embed=error_embed("just one of user, name or email"))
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
            
            embed = (Embed(title="Verification details", description=user.mention)
                     .add_field(name="discord", value=user.name)
                     .add_field(name="name", value=verified_user.name)
                     .add_field(name="email", value=verified_user.email))

            await interaction.followup.send(embed=embed)
            
    
    @app_commands.command(name="remove_verified",
                          description="remove someone's verification")
    @app_commands.describe(user="user to remove")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def remove_verified(self, interaction: Interaction, user: User):
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if await require_verify(interaction) is None:
            return
        
        if await database.verify.delete_verified_user(guild_id, user.id):
            await interaction.followup.send(
                embed=success_embed("removed, their role is still there tho, take it off yourself"))
        else:
            await interaction.followup.send(embed=error_embed("User isn't verified"))

    @app_commands.command(name="add_verified", description="verify someone manually, or change a verified member's name or email")
    @app_commands.describe(user="user to verify or update", name="their name", email="their email")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def add_verified(self, interaction: Interaction, user: User, name: str | None = None, email: str | None = None):
        assert interaction.guild is not None
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        guild_id = interaction.guild_id

        if (server_config := await require_verify(interaction)) is None:
            return

        name = name.strip() or None if name is not None else None
        email = email.strip().lower() or None if email is not None else None
        verified_user = await database.verify.get_verified_user_by_id(guild_id, user.id)

        # an email only clashes with someone else's
        if email and (verified_user is None or email != verified_user.email.lower()):
            other = await database.verify.get_verified_user_by_email(guild_id, email)
            if other is not None and other.user_id != user.id:
                await interaction.followup.send(embed=error_embed("someone else verified already has this email"))
                return

        if verified_user is None:
            await grant_verified(interaction, server_config,
                                 VerifiedUser(user_id=user.id, name=name or MANUAL, email=email or MANUAL),
                                 "verified them",
                                 "verified, but couldn't add the role. it might be missing or above mine, or they left")
            return

        if not name and not email:
            await interaction.followup.send(embed=error_embed("they're already verified, give a new name or email to change it"))
            return
        edited = verified_user.model_copy(update={k: v for k, v in (("name", name), ("email", email)) if v})
        if not await database.verify.update_verified_user(guild_id, edited):
            await interaction.followup.send(embed=error_embed("they got unverified while you were editing, nothing saved"))
            return
        await interaction.followup.send(embed=success_embed(f"updated {user.mention}")
                                        .add_field(name="name", value=edited.name)
                                        .add_field(name="email", value=edited.email))

    @app_commands.command(name="import_verified",
                          description = "import verified users from a CSV")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    @app_commands.describe(csv_file="the CSV file")
    async def import_verified(self, interaction: Interaction, csv_file : Attachment):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        
        if (server_config := await require_verify(interaction)) is None:
            return

        if csv_file.content_type is None or not csv_file.content_type.startswith("text/csv"):
            await interaction.followup.send(embed=error_embed("that's not a CSV"))
            return
        
        try:
            df = pd.read_csv(io.BytesIO(await csv_file.read()))
        except ParserError:
            await interaction.followup.send(embed=error_embed("CSV is badly formatted"))
            return
        except EmptyDataError:
            await interaction.followup.send(embed=error_embed("CSV is empty"))
            return
        
        if set(df.columns) != {"user_id", "name", "email"}:
            await interaction.followup.send(embed=error_embed("CSV columns have to be exactly user_id, name and email"))
            return

        # blank cells would otherwise get saved as the text "nan"
        if df.isna().any(axis=None):
            await interaction.followup.send(embed=error_embed("CSV has blank cells"))
            return

        if not pd.api.types.is_integer_dtype(df["user_id"].dtype):
            await interaction.followup.send(embed=error_embed("user_id has to be a number"))
            return
        
        if not pd.api.types.is_string_dtype(df["name"].dtype):
            await interaction.followup.send(embed=error_embed("name has to be text"))
            return
        
        if not pd.api.types.is_string_dtype(df["email"].dtype):
            await interaction.followup.send(embed=error_embed("email has to be text"))
            return
        
        # one email per account like every other way of verifying, except manual placeholders
        df["email"] = df["email"].str.lower()
        taken = {u.email.lower() for u in server_config.verified_users} - {MANUAL.lower()}
        keep = ~df["email"].isin(list(taken)) & (~df["email"].duplicated() | (df["email"] == MANUAL.lower()))
        to_add = [VerifiedUser(user_id=int(row["user_id"]), name=str(row["name"]), email=str(row["email"]))
                  for row, kept in zip(df.to_dict("records"), keep) if kept]

        await database.verify.bulk_insert_verified_user(interaction.guild.id, to_add)
        await interaction.followup.send(embed=success_embed(
            f"added the users from the CSV\n**note:** skipped {len(df) - len(to_add)} rows with a duplicate or already"
            " verified email, and users with a conflicting user ID weren't added"))

    @app_commands.command(name="export_verified",
                          description = "export verified users to a CSV")
    @has_permission(Permission.VERIFY)
    @app_commands.guild_only()
    async def export_verified(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        
        if (server_config := await require_verify(interaction, users=True)) is None:
            return

        csv_data : dict[str, list[int | str]] = defaultdict(list)
        
        for user in server_config.verified_users:
            csv_data["user_id"].append(user.user_id)
            # names are user chosen and excel runs cells that look like formulas
            csv_data["name"].append(f"'{user.name}" if user.name[:1] in ("=", "+", "-", "@") else user.name)
            csv_data["email"].append(f"'{user.email}" if user.email[:1] in ("=", "+", "-", "@") else user.email)
        
        df = pd.DataFrame(csv_data)
        buffer = io.BytesIO()
        df.to_csv(buffer, index=False)
        buffer.seek(0)
        await interaction.followup.send(
            embed=success_embed("exported"),
            file=File(buffer, "export_verified.csv")
        )
    
    @staticmethod
    async def page_generator(interaction: Interaction, users: list[VerifiedUser]) -> PageGenerator:
        assert interaction.guild is not None
        for user in users:
            member = interaction.guild.get_member(user.user_id)
            yield Page(
                f"{user.name}",
                f"discord: {member.name if member is not None else '(left) ' + str(user.user_id)}\nemail: {user.email}"
            )


async def setup(bot : commands.Bot):
    await bot.add_cog(Verify(bot))
