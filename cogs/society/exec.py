import math
from datetime import timedelta

from discord import app_commands, Embed, Interaction, Role, TextChannel, ForumChannel, TextStyle
from utils.categories import SOCIETY
from discord.ext import commands
from discord.ui import Modal, TextInput

from database import database, Permission
from database.portal import PolicyKind
from utils.embeds import error_embed, success_embed
from utils.permissions import has_permission
from utils.society.portal import (now, local, fmt_dt, parse_date, status_label, policy_lines,
                          audit, PORTAL_COLOR)
from views import PaginationView, PageGenerator, Page

ACTIVITY_GRANT_DAYS = 30
POLICY_KINDS = ["TREASURY", "PRINTING", "ROOM_BOOKING", "CONTENT"]


class PolicyForm(Modal, title="Society policy"):
    def __init__(self, current: list[str]):
        super().__init__()
        self.lines = TextInput(label="One rule per line (shown before the base rules)", style=TextStyle.paragraph,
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

    @app_commands.command(name="set_channels", description="Set where requests and exec notifications are posted.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(exec_channel="New requests and claims are posted here",
                           events_channel="Each content request gets a post/thread here (text or forum channel)",
                           events_role="Pinged for new content requests, and deadline reminders without a portfolio role",
                           reminders="Ping portfolios as content deadlines get close (Default: True)")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def set_channels(self, interaction: Interaction, exec_channel: TextChannel | None = None,
                           events_channel: TextChannel | ForumChannel | None = None,
                           events_role: Role | None = None, reminders: bool = True):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        await database.portal.set_fields(interaction.guild.id, {
            "exec_channel_id": exec_channel.id if exec_channel else None,
            "events_channel_id": events_channel.id if events_channel else None,
            "events_role_id": events_role.id if events_role else None,
            "reminders": reminders,
        })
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
        claims = sorted(await database.claims.list(gid, ["REIMBURSEMENT_PENDING"]), key=lambda c: c.updated_at)
        prints = await database.print_requests.list(gid, ["PENDING_APPROVAL", "PENDING_ARC_SUBMISSION", "SUBMITTED"])
        current = now()

        async def pages() -> PageGenerator:
            for r in content:
                if r.rubric_required and r.rubric_event_id is None and r.status not in ("CANCELLED", "COMPLETED"):
                    yield Page(name=f"🎟️ Rubric event needed: {r.event_name}",
                               value=f"`/requests content_link_rubric {r.id}`, event {fmt_dt(local(r.start))}")
            for b in rooms:
                yield Page(name=f"🏫 Room booking: {b.event_name} ({status_label(b.status)})",
                           value=f"`{b.id}`, {b.date:%a %d %b %Y}, by <@{b.submitter_id}>")
            for c in claims:
                yield Page(name=f"💸 Reimburse ${c.amount:.2f} to a member",
                           value=f"`/claims pay {c.id}`, {c.supplier}, by <@{c.submitter_id}>")
            for p in prints:
                yield Page(name=f"🖨️ Printing ({status_label(p.status)}): {p.file_name}",
                           value=f"`{p.id}`, ${p.cost:.2f}, pickup {fmt_dt(local(p.pickup_at))}")
            for r in content:
                start = local(r.start)
                if (r.rubric_event_id is None or r.status == "CANCELLED" or r.activity_grant_submitted
                        or not (current - timedelta(days=ACTIVITY_GRANT_DAYS) <= start <= current)):
                    continue
                days_left = math.ceil((start + timedelta(days=ACTIVITY_GRANT_DAYS) - current) / timedelta(days=1))
                icon = "🔴" if days_left <= 2 else "🟠" if days_left <= 7 else "🟢"
                yield Page(name=f"{icon} Activity grant: {r.event_name}",
                           value=f"{days_left} days left. Done? `/requests content_grant {r.id}`")

        view = await PaginationView.create(interaction, pages(), title="Exec queue",
                                           no_results_msg="Nothing waiting on an exec 🎉", ephemeral=True)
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
