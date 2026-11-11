from functools import partial
import asyncio
import csv
import io
import re
from datetime import date

import pandas as pd
from discord import app_commands, Attachment, File, Forbidden, HTTPException, Interaction, Member, Role
from utils.categories import SOCIETY
from discord.ext import commands

from database import database, Permission, AhegsEntry, AhegsMeeting, VerifiedUser
from utils.embeds import error_embed, success_embed
from modals.society import meeting_form
from utils.permissions import has_permission
from utils.spreadsheets import no_formulas
from utils.society.portal import now, parse_date, audit
from utils.society.society import verified_answers
from views import PaginationView, PageGenerator, Page

CATEGORIES = ["EXECUTIVE", "SUBCOMMITTEE"]
# Arc rejects files whose columns don't match its templates
COLUMNS = {
    "EXECUTIVE": ["Full name", "zID", "Email", "Executive position", "Date elected", "Period end"],
    "SUBCOMMITTEE": ["Full name", "zID", "Email", "Sub-committee position", "Start date", "End date"],
}
FILE_NAMES = {"EXECUTIVE": "Executives", "SUBCOMMITTEE": "Sub-Committee"}
TERM3_END = (11, 30)
MENTION_REGEX = re.compile(r"<@!?(\d+)>")


def ahegs_year(d: date) -> int:
    return d.year + 1 if (d.month, d.day) > TERM3_END else d.year

def category_for_role(role: str) -> str | None:
    role = role.strip().lower()
    return "EXECUTIVE" if role == "executive" else "SUBCOMMITTEE" if role in ("director", "subcommittee") else None

def row_problems(name: str, zid: str, email: str, entry: AhegsEntry) -> list[str]:
    problems = []
    if not name.strip():
        problems.append("no name")
    if not (zid.isdigit() and len(zid) == 7 and 3_000_000 <= int(zid) <= 6_000_000):
        problems.append("no valid zID (verify with a UNSW email)")
    if "@" not in email:
        problems.append("no email")
    if not entry.position.strip():
        problems.append("no position")
    if entry.end < entry.start:
        problems.append("ends before it starts")
    return problems

def member_hours(user_id: int, entry: AhegsEntry, meetings: list[AhegsMeeting]) -> float:
    return round(sum(m.hours for m in meetings if user_id in m.attendee_ids) + entry.hours_adjustment, 2)

def export_rows(category: str, entries: dict[str, AhegsEntry],
                verified: dict[int, VerifiedUser]) -> list[list]:
    rows = []
    for user_id, entry in entries.items():
        user = verified.get(int(user_id))
        if not entry.included or entry.category != category or user is None:
            continue
        answers = verified_answers(user)
        zid = answers["zid"].removeprefix("z")
        rows.append([answers["name"], int(zid) if zid.isdigit() else "", answers["email"],
                     entry.position, entry.start, entry.end])
    return sorted(rows, key=lambda r: (r[3].lower(), r[0].lower()))

def _to_excel(category: str, rows: list[list]) -> io.BytesIO:
    buffer = io.BytesIO()
    no_formulas(pd.DataFrame(rows, columns=COLUMNS[category])).to_excel(buffer, index=False)
    buffer.seek(0)
    return buffer


class Ahegs(commands.GroupCog, name="ahegs", description="AHEGS records for Arc", group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.remove_menu = app_commands.ContextMenu(name="Remove AHEGS record", callback=self.remove_member_menu)
        bot.tree.add_command(self.remove_menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.remove_menu.name, type=self.remove_menu.type)

    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def remove_member_menu(self, interaction: Interaction, user: Member):
        await self.remove_record(interaction, user, None)

    @staticmethod
    async def verified_users(guild_id: int) -> dict[int, VerifiedUser]:
        config = await database.verify.get_by_id(guild_id)
        return {u.user_id: u for u in config.verified_users} if config else {}

    @app_commands.command(name="add_member", description="Add or update a committee member's AHEGS record.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(start="YYYY-MM-DD (Default: 1 Jan)", end="YYYY-MM-DD (Default: 31 Dec)",
                           hours_adjustment="Hours to add on top of meeting attendance",
                           year="AHEGS year (Default: current)")
    @app_commands.choices(category=[app_commands.Choice(name=c.title(), value=c) for c in CATEGORIES])
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def add_member(self, interaction: Interaction, user: Member, category: str,
                         position: app_commands.Range[str, 1, 100], start: str | None = None, end: str | None = None,
                         hours_adjustment: float = 0.0, included: bool = True, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        year = year or ahegs_year(now().date())
        try:
            entry = AhegsEntry(category=category, position=position,  # type: ignore[arg-type]
                               start=parse_date(start) if start else date(year, 1, 1),
                               end=parse_date(end) if end else date(year, 12, 31),
                               hours_adjustment=hours_adjustment, included=included)
        except ValueError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        verified = await database.verify.get_verified_user_by_id(interaction.guild.id, user.id)
        await database.portal.set_ahegs_entry(interaction.guild.id, year, user.id, entry)
        await audit(interaction.guild.id, interaction.user.id, "UPDATE", "ahegs", str(user.id), f"{year} {position}")
        await interaction.followup.send(embed=success_embed(
            f"Saved {user.mention} as {position} for {year}."
            + ("" if verified else "\n:warning: They aren't verified, so they'll be left out of the export until they verify with `/verify unsw_email`.")))

    @app_commands.command(name="remove_member", description="Remove a member's AHEGS record.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def remove_member(self, interaction: Interaction, user: Member, year: int | None = None):
        await self.remove_record(interaction, user, year)

    @staticmethod
    async def remove_record(interaction: Interaction, user: Member, year: int | None) -> None:
        assert interaction.guild is not None
        year = year or ahegs_year(now().date())
        removed = await database.portal.delete_ahegs_entry(interaction.guild.id, year, user.id)
        if removed:
            await audit(interaction.guild.id, interaction.user.id, "DELETE", "ahegs", str(user.id), str(year))
        await interaction.response.send_message(
            embed=success_embed("Removed.") if removed else error_embed("No record for them that year."), ephemeral=True)

    @app_commands.command(name="import_members",
                          description="Import the committee from a CSV: discord_username, role, title, portfolios, start_date, end_date.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(dry_run="Only preview what would change (Default: True)",
                           give_portfolio_roles="Give members their portfolios' roles (Default: True)")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def import_members(self, interaction: Interaction, csv_file: Attachment, dry_run: bool = True,
                             give_portfolio_roles: bool = True, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if csv_file.size > 2 * 1024 * 1024:
            await interaction.followup.send(embed=error_embed("The file must be 2 MB or less."))
            return
        year = year or ahegs_year(now().date())
        try:
            text = (await csv_file.read()).decode("utf-8-sig")
        except UnicodeDecodeError:
            await interaction.followup.send(embed=error_embed("The file must be a UTF-8 CSV."))
            return
        reader = csv.DictReader(io.StringIO(text))
        reader.fieldnames = [h.strip().lower().replace(" ", "_") for h in reader.fieldnames or []]
        if not {"role", "title"} <= set(reader.fieldnames) or not {"discord_username", "discord_id"} & set(reader.fieldnames):
            await interaction.followup.send(embed=error_embed(
                "Needs `role`, `title` and `discord_username` (or `discord_id`) columns."))
            return

        members = {m.name.lower(): m for m in interaction.guild.members}
        society = await database.society.get_by_id(interaction.guild.id)
        portfolio_roles = society.portfolio_roles if society else {}
        known_portfolios = set(society.portfolio_transactions) if society else set()

        plan: list[tuple[Member, AhegsEntry, list[str]]] = []
        errors: list[str] = []
        seen: set[int] = set()
        for line, row in enumerate(reader, start=2):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            ident = row.get("discord_id") or row.get("discord_username", "")
            member = interaction.guild.get_member(int(ident)) if ident.isdigit() else members.get(ident.lower().lstrip("@"))
            category = category_for_role(row["role"])
            if member is None:
                errors.append(f"Row {line}: no server member `{ident}`")
                continue
            if category is None:
                errors.append(f"Row {line}: role must be executive, director or subcommittee")
                continue
            if member.id in seen:
                errors.append(f"Row {line}: {member.name} is listed twice")
                continue
            seen.add(member.id)
            try:
                entry = AhegsEntry(category=category, position=row["title"] or row["role"].title(),  # type: ignore[arg-type]
                                   start=parse_date(row["start_date"]) if row.get("start_date") else date(year, 1, 1),
                                   end=parse_date(row["end_date"]) if row.get("end_date") else date(year, 12, 31))
            except ValueError as e:
                errors.append(f"Row {line}: {e}")
                continue
            portfolios = list(dict.fromkeys(p.strip().lower() for p in row.get("portfolios", "").split(";") if p.strip()))
            plan.append((member, entry, [] if category == "EXECUTIVE" else portfolios))

        summary = "\n".join(f"{'Add' if not dry_run else 'Would add'} {m.mention}: {e.category.title()}, {e.position}"
                            + (f" ({', '.join(p)})" if p else "") for m, e, p in plan)
        if errors:
            await interaction.followup.send(embed=error_embed(
                ("Nothing was imported, fix these first:\n" if not dry_run else "") + "\n".join(errors)[:3900]))
            if not dry_run:
                return
        if dry_run or not plan:
            await interaction.followup.send(embed=success_embed((summary or "Nothing to import.")[:4000]
                                                                + "\n\nRun again with `dry_run: False` to import."),
                                            ephemeral=True)
            return

        role_failures = 0
        portfolio_failures: list[str] = []
        for member, entry, portfolios in plan:
            await database.portal.set_ahegs_entry(interaction.guild.id, year, member.id, entry)
            for portfolio in portfolios:
                if portfolio not in known_portfolios:
                    if (err := await database.society.create_portfolio(interaction.guild.id, portfolio)) is not None:
                        portfolio_failures.append(f"{portfolio}: {err}")
                        continue
                    known_portfolios.add(portfolio)
                role = interaction.guild.get_role(portfolio_roles.get(portfolio, 0))
                if give_portfolio_roles and role is not None and role not in member.roles:
                    try:
                        await member.add_roles(role, reason="AHEGS import")
                    except (Forbidden, HTTPException):
                        role_failures += 1
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "ahegs", str(year), f"imported {len(plan)}")
        await interaction.followup.send(embed=success_embed(
            summary[:3300] + (f"\n\n:warning: Couldn't give {role_failures} portfolio roles (check the bot's role position)."
                              if role_failures else "")
            + (("\n\n:warning: Portfolios not created:\n" + "\n".join(portfolio_failures))[:500] if portfolio_failures else "")))

    @app_commands.command(name="meeting", description="Record a meeting and who attended, for AHEGS hours.",
                          extras={"permission": Permission.EXEC})
    @app_commands.describe(attendees="Mention everyone who attended",
                           role="Or: count everyone with this role as attending")
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def meeting(self, interaction: Interaction, attendees: str = "", role: Role | None = None):
        assert interaction.guild is not None
        form = meeting_form()
        await form.send(interaction, retry=partial(self.meeting.callback, self, attendees=attendees, role=role))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        assert interaction.guild is not None
        title, date = form["title"], form["date"]
        try:
            hours = float(form["hours"])
        except ValueError:
            hours = -1.0
        if not 0 <= hours <= 24:
            await form.fail("Hours must be a number from 0 to 24.")
            return
        try:
            meeting_date = parse_date(date)
        except ValueError as e:
            await form.fail(str(e))
            return
        ids = {int(i) for i in MENTION_REGEX.findall(attendees)} | {m.id for m in (role.members if role else [])}
        if not ids:
            await form.fail("Mention the attendees or give a role.")
            return
        meeting = AhegsMeeting(title=title, date=meeting_date, hours=hours, attendee_ids=sorted(ids))
        year = ahegs_year(meeting_date)
        await database.portal.push(interaction.guild.id, f"ahegs_meetings.{year}", meeting.model_dump())
        await audit(interaction.guild.id, interaction.user.id, "CREATE", "ahegs_meeting", meeting.id, title)
        await interaction.followup.send(embed=success_embed(
            f"Recorded {title} ({hours}h) with {len(ids)} attendees for {year}. ID `{meeting.id}`."))

    @app_commands.command(name="delete_meeting", description="Delete a recorded meeting.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def delete_meeting(self, interaction: Interaction, meeting_id: str, year: int | None = None):
        assert interaction.guild is not None
        year = year or ahegs_year(now().date())
        deleted = await database.portal.pull(interaction.guild.id, f"ahegs_meetings.{year}", {"id": meeting_id})
        if deleted:
            await audit(interaction.guild.id, interaction.user.id, "DELETE", "ahegs_meeting", meeting_id, str(year))
        await interaction.response.send_message(
            embed=success_embed("Deleted.") if deleted else error_embed("Meeting not found that year."), ephemeral=True)

    @app_commands.command(name="list_members", description="AHEGS records with hours and anything Arc would reject.",
                          extras={"permission": Permission.EXEC})
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def list_members(self, interaction: Interaction, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        year = year or ahegs_year(now().date())
        config, verified = await asyncio.gather(database.portal.get_or_default(interaction.guild.id),
                                                self.verified_users(interaction.guild.id))
        entries = config.ahegs.get(str(year), {})
        meetings = config.ahegs_meetings.get(str(year), [])

        async def pages() -> PageGenerator:
            for user_id, entry in sorted(entries.items(), key=lambda kv: (kv[1].category, kv[1].position)):
                user = verified.get(int(user_id))
                answers = verified_answers(user) if user else {"name": "", "zid": "", "email": ""}
                problems = row_problems(answers["name"], answers["zid"].removeprefix("z"), answers["email"], entry)
                yield Page(name=f"{entry.position} ({entry.category.title()})" + ("" if entry.included else " [excluded]"),
                           value=f"<@{user_id}> {answers['name']} {answers['zid']}"
                                 f"\n{entry.start:%d/%m/%Y} – {entry.end:%d/%m/%Y}, "
                                 f"{member_hours(int(user_id), entry, meetings)}h"
                                 + (f"\n:warning: {', '.join(problems)}" if problems else ""))
        view = await PaginationView.create(interaction, pages(), title=f"AHEGS {year}",
                                           description=f"{len(meetings)} meetings recorded.", ephemeral=True)
        await view.wait()

    @app_commands.command(name="export", description="Export Arc's AHEGS spreadsheet.",
                          extras={"permission": Permission.EXEC})
    @app_commands.choices(category=[app_commands.Choice(name=c.title(), value=c) for c in CATEGORIES])
    @app_commands.guild_only()
    @has_permission(Permission.EXEC)
    async def export(self, interaction: Interaction, category: str, year: int | None = None):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        year = year or ahegs_year(now().date())
        config, verified = await asyncio.gather(database.portal.get_or_default(interaction.guild.id),
                                                self.verified_users(interaction.guild.id))
        entries = config.ahegs.get(str(year), {})
        rows = export_rows(category, entries, verified)
        skipped = sum(1 for uid, e in entries.items()
                      if e.included and e.category == category and int(uid) not in verified)
        if not rows:
            await interaction.followup.send(embed=error_embed(f"No {category.lower()} records for {year}."))
            return
        buffer = await asyncio.to_thread(_to_excel, category, rows)
        await interaction.followup.send(
            embed=success_embed(f"{len(rows)} rows." + (f"\n:warning: {skipped} unverified members left out." if skipped else "")),
            file=File(buffer, f"{FILE_NAMES[category]} AHEGS {year}.xlsx"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Ahegs(bot))
