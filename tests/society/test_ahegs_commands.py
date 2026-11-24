import io
from datetime import date, datetime
from types import SimpleNamespace

import openpyxl
import pytest

from cogs.society.ahegs import Ahegs, ahegs_year
from database import database, VerifiedUser
from tests.society.harness import invoke_modal, FakeInteraction, FakeMember, FakeRole, invoke
from utils.permissions import PermissionError
from utils.society.portal import now

YEAR = 2026


MEETING = {"title", "date", "hours"}

async def verify(soc, member: FakeMember, name: str, email: str):
    if await database.verify.get_by_id(soc.guild.id) is None:
        await database.verify.set_settings(soc.guild.id, 1, 2)
    await database.verify.insert_verified_user(soc.guild.id, VerifiedUser(user_id=member.id, name=name, email=email))


def attachment(text: str | bytes, size: int | None = None):
    data = text.encode() if isinstance(text, str) else text

    async def read():
        return data
    return SimpleNamespace(size=len(data) if size is None else size, read=read, filename="committee.csv")


async def entries(soc, year=YEAR) -> dict:
    return (await database.portal.get_or_default(soc.guild.id)).ahegs.get(str(year), {})


def xlsx_rows(file) -> list[tuple]:
    file.fp.seek(0)
    return list(openpyxl.load_workbook(io.BytesIO(file.fp.read())).active.iter_rows(values_only=True))


async def test_ahegs_commands_need_exec(soc):
    cog = Ahegs(soc.bot)
    with pytest.raises(PermissionError):
        await invoke(cog.export, FakeInteraction(soc.bot, soc.member), category="EXECUTIVE")
    with pytest.raises(PermissionError):
        await invoke(cog.remove_menu, FakeInteraction(soc.bot, soc.member), soc.exec)


async def test_add_member_saves_entry(soc):
    cog = Ahegs(soc.bot)
    await verify(soc, soc.exec, "Ash Exec", "z5111111@ad.unsw.edu.au")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.add_member, itx, user=soc.exec, category="EXECUTIVE", position="President",
                 start="2026-02-01", hours_adjustment=1.5, year=YEAR)
    assert f"saved {soc.exec.mention} as President for {YEAR}" in itx.text() and "aren't verified" not in itx.text()
    entry = (await entries(soc))[str(soc.exec.id)]
    assert (entry.category, entry.position, entry.start, entry.end, entry.hours_adjustment, entry.included) == (
        "EXECUTIVE", "President", date(2026, 2, 1), date(2026, 12, 31), 1.5, True)
    audit = await database.audit._col.find_one({"guild_id": soc.guild.id, "entity_type": "ahegs"})
    assert audit and audit["details"] == f"{YEAR} President"

    # updating overwrites, unverified members get a warning
    again = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.add_member, again, user=soc.member, category="SUBCOMMITTEE", position="Marketing Director",
                 year=YEAR)
    assert "aren't verified" in again.text()
    assert set(await entries(soc)) == {str(soc.exec.id), str(soc.member.id)}


async def test_add_member_bad_date(soc):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Ahegs(soc.bot).add_member, itx, user=soc.exec, category="EXECUTIVE", position="President",
                 start="first of feb", year=YEAR)
    assert "Error" in itx.last.embed.title and "`first of feb` isn't" in itx.text()  # type: ignore[union-attr]
    assert await entries(soc) == {}


async def test_add_member_default_year(soc):
    await invoke(Ahegs(soc.bot).add_member, FakeInteraction(soc.bot, soc.exec), user=soc.exec,
                 category="EXECUTIVE", position="President")
    year = ahegs_year(now().date())
    assert (await entries(soc, year))[str(soc.exec.id)].start == date(year, 1, 1)


async def test_remove_member_and_context_menu(soc):
    cog = Ahegs(soc.bot)
    for user in (soc.exec, soc.member):
        await invoke(cog.add_member, FakeInteraction(soc.bot, soc.exec), user=user, category="EXECUTIVE",
                     position="Officer")

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.remove_member, itx, user=soc.exec)
    assert "removed" in itx.text()
    year = ahegs_year(now().date())
    assert str(soc.exec.id) not in await entries(soc, year)

    missing = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.remove_member, missing, user=soc.exec)
    assert "no record for them that year" in missing.text()
    wrong_year = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.remove_member, wrong_year, user=soc.member, year=1999)
    assert "no record" in wrong_year.text()

    assert soc.bot.tree.get_command("Remove AHEGS record", type=cog.remove_menu.type) is cog.remove_menu
    menu = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.remove_menu, menu, soc.member)
    assert "removed" in menu.text() and menu.last.ephemeral
    assert await entries(soc, year) == {}

    await cog.cog_unload()
    assert soc.bot.tree.get_command("Remove AHEGS record", type=cog.remove_menu.type) is None


# --- import ---

CSV = """Discord Username,Role,Title,Portfolios,Start Date,End Date
{exec},Executive,President,,2026-01-15,2026-11-30
@{member},Director,Events Director,Events; Socials;events,,
"""


async def test_import_members_dry_run_then_import(soc):
    await database.society.create_portfolio(soc.guild.id, "events")
    events_role = FakeRole(soc.guild, "Events")
    await database.society.set_portfolio_role(soc.guild.id, "events", events_role.id)
    cog = Ahegs(soc.bot)
    csv_file = CSV.format(exec=soc.exec.name.upper(), member=soc.member.name)

    dry = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, dry, csv_file=attachment("﻿" + csv_file), year=YEAR)
    assert f"would add {soc.exec.mention}: Executive, President" in dry.text()
    assert f"would add {soc.member.mention}: Subcommittee, Events Director (events, socials)" in dry.text()
    assert await entries(soc) == {}

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, itx, csv_file=attachment(csv_file), dry_run=False, year=YEAR)
    assert f"added {soc.member.mention}" in itx.text()
    saved = await entries(soc)
    assert (saved[str(soc.exec.id)].start, saved[str(soc.exec.id)].end) == (date(2026, 1, 15), date(2026, 11, 30))
    assert (saved[str(soc.member.id)].category, saved[str(soc.member.id)].start) == ("SUBCOMMITTEE", date(YEAR, 1, 1))
    society = await database.society.get_by_id(soc.guild.id)
    assert {"events", "socials"} <= set(society.portfolio_transactions)  # type: ignore[union-attr]
    assert events_role in soc.member.roles and events_role not in soc.exec.roles


async def test_import_members_errors(soc):
    cog = Ahegs(soc.bot)
    big = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, big, csv_file=attachment("x", size=3 * 1024 * 1024))
    assert "too big, max 2 MB" in big.text()

    binary = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, binary, csv_file=attachment(b"\xff\xfe\x00bad"))
    assert "UTF-8 csv" in binary.text()

    cols = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, cols, csv_file=attachment("name,title\nAsh,President\n"))
    assert "csv needs `role`, `title`" in cols.text()

    rows = (f"discord_id,role,title,start_date\n{soc.exec.id},executive,President,\n"
            f"nobody,executive,Treasurer,\n{soc.member.id},captain,Captain,\n{soc.exec.id},executive,Again,\n"
            f"{soc.admin.id},subcommittee,Helper,31/31/2026\n")
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, itx, csv_file=attachment(rows), dry_run=False, year=YEAR)
    text = itx.text()
    assert "nothing imported" in text
    assert "row 3: no member `nobody` in the server" in text
    assert "row 4: role has to be executive" in text
    assert f"row 5: {soc.exec.name} is in there twice" in text
    assert "row 6:" in text
    assert await entries(soc) == {}

    empty = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_members, empty, csv_file=attachment("discord_id,role,title\n"), dry_run=False)
    assert "nothing to import" in empty.text()


# --- meetings, list, export ---

async def test_meeting_delete_and_list_hours(soc):
    cog = Ahegs(soc.bot)
    await verify(soc, soc.exec, "Ash Exec", "z5111111@ad.unsw.edu.au")
    for user in (soc.exec, soc.member):
        await invoke(cog.add_member, FakeInteraction(soc.bot, soc.exec), user=user, category="EXECUTIVE",
                     position="Officer", hours_adjustment=0.5, year=YEAR)

    nobody = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(cog.meeting, nobody, MEETING, title="AGM", date="2026-03-01", hours=2)
    assert "mention the attendees" in nobody.text()

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(cog.meeting, itx, MEETING, title="Exec meeting", date="2026-03-01", hours=2,
                 attendees=f"<@{soc.exec.id}> and <@!{soc.member.id}>", role=soc.exec_role)
    assert "with 2 attendees for 2026" in itx.text()
    await invoke_modal(cog.meeting, FakeInteraction(soc.bot, soc.exec), MEETING, title="Planning", date="2026-04-01", hours=1.25,
                 role=soc.exec_role)
    # after 30 Nov counts for next year's AHEGS
    late = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(cog.meeting, late, MEETING, title="Handover", date="2026-12-05", hours=3, role=soc.exec_role)
    assert "for 2027" in late.text()

    meetings = (await database.portal.get_or_default(soc.guild.id)).ahegs_meetings
    assert [m.title for m in meetings["2026"]] == ["Exec meeting", "Planning"]
    assert meetings["2026"][0].attendee_ids == sorted([soc.exec.id, soc.member.id])
    assert meetings["2026"][0].date == date(2026, 3, 1)

    shown = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.list_members, shown, year=YEAR)
    text = shown.text()
    assert "2 meetings logged" in text
    assert f"<@{soc.exec.id}> Ash Exec z5111111\n01/01/2026 – 31/12/2026, 3.75h" in text  # 2 + 1.25 + 0.5
    assert f"<@{soc.member.id}>" in text and "2.5h" in text and "no valid zID" in text  # unverified: problems shown

    gone = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete_meeting, gone, meeting_id=meetings["2026"][1].id, year=YEAR)
    assert "deleted" in gone.text()
    again = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.delete_meeting, again, meeting_id=meetings["2026"][1].id, year=YEAR)
    assert "no meeting with that id" in again.text()
    assert len((await database.portal.get_or_default(soc.guild.id)).ahegs_meetings["2026"]) == 1


async def test_meeting_bad_date_message(soc):
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke_modal(Ahegs(soc.bot).meeting, itx, MEETING, title="AGM", date="soon", hours=2, role=soc.exec_role)
    assert "`soon` isn't" in itx.text() and itx.last.ephemeral
    assert (await database.portal.get_or_default(soc.guild.id)).ahegs_meetings == {}


async def test_export_spreadsheet(soc):
    cog = Ahegs(soc.bot)
    empty = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.export, empty, category="EXECUTIVE", year=YEAR)
    assert f"no executive records for {YEAR}" in empty.text()

    bo = FakeMember(soc.guild, "Bo")
    await verify(soc, soc.exec, "Ash Exec", "z5111111@ad.unsw.edu.au")
    await verify(soc, bo, "Bo Treasurer", "z5222222@unsw.edu.au")
    await verify(soc, soc.admin, "Admin", "admin@gmail.com")
    add = [(soc.exec, "EXECUTIVE", "President", True), (bo, "EXECUTIVE", "Arc Delegate", True),
           (soc.member, "EXECUTIVE", "Secretary", True),  # unverified so skipped
           (soc.admin, "EXECUTIVE", "Ghost", False),  # excluded
           ]
    for user, category, position, included in add:
        await invoke(cog.add_member, FakeInteraction(soc.bot, soc.exec), user=user, category=category,
                     position=position, included=included, start="2026-01-15", end="2026-11-30", year=YEAR)
    await invoke(cog.add_member, FakeInteraction(soc.bot, soc.exec), user=soc.admin, category="SUBCOMMITTEE",
                 position="Helper", year=YEAR + 1)

    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.export, itx, category="EXECUTIVE", year=YEAR)
    assert "2 rows" in itx.text() and "1 unverified members left out" in itx.text()
    (sheet,) = itx.files()
    assert sheet.filename == f"Executives AHEGS {YEAR}.xlsx"
    rows = xlsx_rows(sheet)
    assert rows[0] == ("Full name", "zID", "Email", "Executive position", "Date elected", "Period end")
    assert rows[1:] == [
        ("Bo Treasurer", 5222222, "z5222222@unsw.edu.au", "Arc Delegate", datetime(2026, 1, 15), datetime(2026, 11, 30)),
        ("Ash Exec", 5111111, "z5111111@ad.unsw.edu.au", "President", datetime(2026, 1, 15), datetime(2026, 11, 30)),
    ]

    sub = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.export, sub, category="SUBCOMMITTEE", year=YEAR + 1)
    rows = xlsx_rows(sub.files()[0])
    assert sub.files()[0].filename == f"Sub-Committee AHEGS {YEAR + 1}.xlsx"
    assert rows[0][3] == "Sub-committee position"
    assert rows[1][:4] == ("Admin", None, "admin@gmail.com", "Helper")  # non UNSW email, blank zID
