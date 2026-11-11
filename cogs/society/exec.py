from functools import partial
import math
from datetime import timedelta

from discord import app_commands, Embed, Interaction, Role, TextChannel, ForumChannel, TextStyle
from utils.categories import SOCIETY
from discord.ext import commands
from discord.ui import Modal, TextInput

from database import database, Permission, ExecDetails
from database.portal import BOOKING_CONTACT_FIELDS, CLOSED_ROOM_STATUSES
from utils.embeds import success_embed, error_embed
from modals.society import details_form
from utils.permissions import has_permission
from utils.society.portal import (now, local, fmt_dt, status_label, policy_lines,
                          audit, PORTAL_COLOR, clean_zid, valid_phone)
from views import PaginationView, PageGenerator, Page
from cogs.society.claims import OPEN_CLAIMS

ACTIVITY_GRANT_DAYS = 30
POLICY_KINDS = ["TREASURY", "PRINTING", "ROOM_BOOKING", "CONTENT"]


class PolicyForm(Modal, title="Society policy"):
    def __init__(self, current: list[str]):
        super().__init__(timeout=600)  # set_policy waits on this, closing a modal sends no event
        self.lines = TextInput(label="One rule per line (before base rules)", style=TextStyle.paragraph,
                               default="\n".join(current), required=False, max_length=4000)
        self.add_item(self.lines)
        self.submit_interaction: Interaction | None = None

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer(ephemeral=True)
        self.stop()


class Exec(commands.GroupCog, name="exec", description="Exec queue, audit log and policies", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="set_details", description="Save the contact details put on Arc forms you submit.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_details(self, interaction: Interaction):
        guild_id = interaction.guild_id
        assert guild_id is not None
        current = await database.exec_details.get_by_id(interaction.user.id)
        form = details_form("Exec details", current and current.full_name, current and current.zid, current and current.phone,
                            current and current.position_in(guild_id), position_required=True)
        await form.send(interaction, retry=partial(self.set_details.callback, self))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        full_name, phone, position = form["full_name"], form["phone"], form["position"]
        zid = clean_zid(form["zid"])
        if zid is None:
            await form.fail("zID must be 7 digits, e.g. z1234567.")
            return
        if not valid_phone(phone):
            await form.fail("Phone must be a phone number, e.g. 0400 000 000.")
            return
        details = ExecDetails(_id=interaction.user.id, full_name=full_name.strip(), zid=zid, phone=phone.strip())
        position = position.strip()
        await database.exec_details.save(details, guild_id, position)
        await interaction.followup.send(embed=success_embed(
            f"Saved. Arc forms you submit will list {details.full_name}, {position} ({details.email}, {details.phone})."
            "\nYour position is only for this server, the rest applies everywhere."))

    @app_commands.command(name="clear_details", description="Delete your saved exec contact details.")
    async def clear_details(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        deleted = await database.exec_details.delete_by_id(interaction.user.id)
        await database.room_bookings.clear_fields(interaction.user.id, CLOSED_ROOM_STATUSES, BOOKING_CONTACT_FIELDS)
        await interaction.followup.send(embed=success_embed("Deleted." if deleted else "You had no details saved."))

    @app_commands.command(name="set_channels", description="Set where requests and exec notifications are posted.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(exec_channel="New requests and claims are posted here",
                           events_channel="Each content request gets a post/thread here (text or forum channel)",
                           events_role="Pinged for new content requests, and deadline reminders without a portfolio role",
                           reminders="Ping portfolios as content deadlines get close (Default: unchanged)")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_channels(self, interaction: Interaction, exec_channel: TextChannel | None = None,
                           events_channel: TextChannel | ForumChannel | None = None,
                           events_role: Role | None = None, reminders: bool | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        # shortcut: options left out stay as they are so a channel can't be unset, add clear options if that's needed
        fields = {key: value for key, value in (
            ("exec_channel_id", exec_channel.id if exec_channel else None),
            ("events_channel_id", events_channel.id if events_channel else None),
            ("events_role_id", events_role.id if events_role else None),
            ("reminders", reminders)) if value is not None}
        if not fields:
            await interaction.followup.send(embed=error_embed("Give at least one option to change."))
            return
        await database.portal.set_fields(interaction.guild.id, fields)
        await interaction.followup.send(embed=success_embed("Channels saved."))

    @app_commands.command(name="queue", description="Everything waiting on an executive.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def queue(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild.id
        content = await database.content_requests.list(gid)
        rooms = await database.room_bookings.list(gid, ["SUBMITTED", "UNDER_REVIEW"])
        claims = sorted(await database.claims.list(gid, OPEN_CLAIMS),
                        key=lambda c: c.updated_at)
        prints = await database.print_requests.list(gid, ["PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "SUBMITTED"])
        current = now()

        async def pages() -> PageGenerator:
            for r in content:
                if r.rubric_required and r.rubric_event_id is None and r.status not in ("CANCELLED", "COMPLETED"):
                    yield Page(name=f":tickets: Rubric event needed: {r.event_name}",
                               value=f"`/requests content link_rubric {r.id}`, event {fmt_dt(local(r.start))}")
            for b in rooms:
                yield Page(name=f":school: Room booking: {b.event_name} ({status_label(b.status)})",
                           value=f"`/requests room accept {b.id}`, {b.date:%a %d %b %Y}, by <@{b.submitter_id}>")
            for c in claims:
                new = c.status == "PENDING_APPROVAL"
                yield Page(name=f":pencil: Accept ${c.amount:.2f} claim" if new else f":money_with_wings: Reimburse ${c.amount:.2f} to a member",
                           value=f"`/claims {'accept' if new else 'pay'} {c.id}`, {c.supplier}, by <@{c.submitter_id}>")
            for p in prints:
                yield Page(name=f":printer: Printing ({status_label(p.status)}): {p.file_name}",
                           value=f"`{p.id}`, ${p.cost:.2f}, pickup {fmt_dt(local(p.pickup_at))}")
            for r in content:
                start = local(r.start)
                if (r.rubric_event_id is None or r.status == "CANCELLED" or r.activity_grant_submitted
                        or not (current - timedelta(days=ACTIVITY_GRANT_DAYS) <= start <= current)):
                    continue
                days_left = math.ceil((start + timedelta(days=ACTIVITY_GRANT_DAYS) - current) / timedelta(days=1))
                icon = ":red_circle:" if days_left <= 2 else ":orange_circle:" if days_left <= 7 else ":green_circle:"
                yield Page(name=f"{icon} Activity grant: {r.event_name}",
                           value=f"{days_left} days left. Submit it with `/event commit {r.rubric_event_id}`")

        view = await PaginationView.create(interaction, pages(), title="Exec queue",
                                           no_results_msg="Nothing waiting on an exec :tada:", ephemeral=True)
        await view.wait()

    @app_commands.command(name="audit", description="Who did what with requests and claims.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def audit_log(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        entries = await database.audit.recent(interaction.guild.id)

        async def pages() -> PageGenerator:
            for e in entries:
                yield Page(name=f"{e.action} {e.entity_type} `{e.entity_id}`",
                           value=f"<@{e.user_id}> {fmt_dt(local(e.at))}" + (f"\n{e.details}" if e.details else ""))
        view = await PaginationView.create(interaction, pages(), title="Audit log",
                                           description="Most recent first (last 200).", ephemeral=True)
        await view.wait()

    @app_commands.command(name="set_policy", description="Edit your society's own rules for a request type.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(kind=[app_commands.Choice(name=status_label(k), value=k) for k in POLICY_KINDS])
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_policy(self, interaction: Interaction, kind: str):
        assert interaction.guild is not None
        config = await database.portal.get_or_default(interaction.guild.id)
        form = PolicyForm(config.policies.get(kind, []))
        await interaction.response.send_modal(form)
        if await form.wait() or form.submit_interaction is None:
            return  # timed out
        lines = [line.strip() for line in form.lines.value.splitlines() if line.strip()]
        await database.portal.set_fields(interaction.guild.id, {f"policies.{kind}": lines})
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "policy", kind, f"{len(lines)} lines")
        await form.submit_interaction.followup.send(embed=success_embed(f"Saved {len(lines)} rules."), ephemeral=True)

    @app_commands.command(name="policies", description="Show the rules members agree to for each request type.")
    @app_commands.guild_only()
    async def policies(self, interaction: Interaction):
        assert interaction.guild is not None
        config = await database.portal.get_or_default(interaction.guild.id)
        embed = Embed(title="Request policies", color=PORTAL_COLOR)
        for kind in POLICY_KINDS:
            lines = policy_lines(config, kind)  # type: ignore[arg-type]
            embed.add_field(name=status_label(kind).title(),
                            value="\n".join(f"• {line}" for line in lines)[:1024] or "None", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Exec(bot))
