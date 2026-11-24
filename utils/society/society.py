from discord import app_commands, Interaction
from discord.ext import commands


from database import database, Transaction, SocietyConfig, VerifiedUser
from database.society import stale_event, prepare_first
from utils.embeds import error_embed
from utils.society.google import fetch_form_responses, fetch_form_questions, answer_keyword
from utils.society.receipts import attendance_questions
from utils.email import ZID_REGEX, UNSW_EMAIL_REGEX
import io
from datetime import date
from utils.society.arc_ie import ie_spreadsheet
from decimal import Decimal

import asyncio

import zipfile



async def prepared_society(interaction: Interaction, event_id: str, allow_stale: bool = False) -> SocietyConfig | None:
    """allow_stale: commit, cull and status still work on an event past its grant deadline."""
    assert interaction.guild is not None
    society = await database.society.get_by_id(interaction.guild.id)
    if society is None or event_id not in society.event_transactions:
        await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
        return None
    if not allow_stale and society.is_stale(event_id):
        await interaction.followup.send(embed=error_embed(stale_event(event_id)))
        return None
    return society

async def export_income_and_expenditure_spreadsheet(
    transactions: list[Transaction],
    name: str,
    financial_year_end: tuple[int, int],
    financial_year: int
    ) -> io.BytesIO:
    end = date(financial_year, *financial_year_end)
    return await ie_spreadsheet(transactions, name, financial_year, f"year ended {end.day} {end:%B %Y}")

def __bundle_receipts_to_zip(receipt_files : list[tuple[io.BytesIO, str]]) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zip_file:
        for i, (receipt_file, file_name) in enumerate(receipt_files):
            zip_file.writestr(f"{i}_{file_name}", receipt_file.getvalue())
    
    buffer.seek(0)
    return buffer

async def bundle_receipts_to_zip(receipt_files : list[tuple[io.BytesIO, str]]) -> io.BytesIO:
    return await asyncio.to_thread(__bundle_receipts_to_zip, receipt_files)

class FormIDTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str):
        if not value.startswith("https://docs.google.com/forms/d/"):
            raise commands.BadArgument(
                "link has to look like `https://docs.google.com/forms/d/...`")
        # .../d/<id>/edit?usp=sharing, .../d/e/<id>/viewform to <id>
        value = value.removeprefix("https://docs.google.com/forms/d/").removeprefix("e/").split("/")[0].split("?")[0]
        if not value:
            raise commands.BadArgument(
                "link has to look like `https://docs.google.com/forms/d/...`")

        return value


type FormIDInput = app_commands.Transform[str, FormIDTransformer]

class PortfolioTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str | None):
        if value is None:
            return None

        return value.lower()

type PortfolioInput = app_commands.Transform[str, PortfolioTransformer]


class EventIdTransformer(app_commands.Transformer):
    # one spelling per event, rubric ids are numbers so "0777" and "777" are the same event
    async def transform(self, interaction: Interaction, value: str) -> str:
        if not value.strip().isdecimal():
            raise commands.BadArgument("event IDs are numbers")
        return str(int(value))

type EventIdInput = app_commands.Transform[str, EventIdTransformer]

type PortfolioOptionalInput = app_commands.Transform[str | None, PortfolioTransformer]


RECENT_EVENTS, RECENT_EVENTS_TTL = 25, 180 * 24 * 60 * 60


async def recent_events(guild_id: int) -> list[tuple[str, str]]:
    """(name, event id) of the guild's events, most recently used first."""
    return [(name, event_id) for name, event_id in await database.cache.get(f"recent_events:{guild_id}") or []]


async def remember_event(guild_id: int, name: str, event_id: str):
    # shortcut: read-modify-write, two commands at the same instant can drop one; it's only autocomplete hints
    events = [e for e in await recent_events(guild_id) if e[1] != event_id]
    await database.cache.set(f"recent_events:{guild_id}", [(name, event_id), *events][:RECENT_EVENTS], RECENT_EVENTS_TTL)


async def forget_event(guild_id: int, event_id: str):
    events = await recent_events(guild_id)
    await database.cache.set(f"recent_events:{guild_id}", [e for e in events if e[1] != event_id], RECENT_EVENTS_TTL)


async def event_id_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    if interaction.guild_id is None:
        return []
    return [app_commands.Choice(name=event_name[:100], value=event_id) for event_name, event_id in await recent_events(interaction.guild_id)
            if current in event_id or current.lower() in event_name.lower()]


def calculate_owings(transactions: list[Transaction]) -> dict[str, Decimal]:
    owings: dict[str, Decimal] = {}
    display_names: dict[str, str] = {}
    for t in transactions:
        if t.person is None or t.settled:
            continue
        name = display_names.setdefault(t.person.casefold(), t.person)
        owings[name] = owings.get(name, Decimal("0")) + (t.amount if t.type == "DR" else -t.amount)
    return owings

def owing_line(person: str, amount: Decimal) -> str:
    if amount > 0:
        return f"society owes **{person}** ${amount:.2f}"
    if amount < 0:
        return f"**{person}** owes society ${-amount:.2f}"
    return f"**{person}** is settled"

def record_zid(record: dict[str, str]) -> str:
    # "Full name (as on zID)" mentions zid too, so take the zid column whose answer is a zid
    return next((z for k, v in record.items() if "zid" in k.lower() and ZID_REGEX.match(z := v.strip().lower())), "")

def parse_zids(records: list[dict[str, str]]) -> tuple[set[str], int]:
    valid: set[str] = set()
    invalid = 0
    for record in records:
        zid = record_zid(record)
        if zid:
            valid.add(zid)
        else:
            invalid += 1
    return valid, invalid

async def verified_zids(guild_id: int) -> set[str]:
    config = await database.verify.get_by_id(guild_id)
    if config is None:
        return set()
    return {z for u in config.verified_users if (z := verified_answers(u)["zid"])}

def verified_answers(user: VerifiedUser) -> dict[str, str]:
    email = user.email.lower()
    local = email.split("@")[0]
    zid = local if UNSW_EMAIL_REGEX.match(email) and ZID_REGEX.match(local) else ""
    return {"zid": zid, "name": user.name, "email": user.email}

async def attendance_records(guild_id: int, society: SocietyConfig, event_key: str) -> list[dict[str, str]]:
    # check-ins that reached the form are already in its responses
    form_id = society.form_id_lookup.get(event_key)
    records = await fetch_form_responses(form_id) if form_id else []
    pending = [u for u, submitted in society.reaction_attendance.get(event_key, {}).items() if not submitted]
    times = society.checkin_times.get(event_key, {})
    # reuse the form's own questions so check ins land in the same columns, title -> zid/name/email
    columns: dict[str, str] = {}
    if pending and form_id:
        questions = await fetch_form_questions(form_id)
        picked = await attendance_questions(questions) if questions else None
        if picked is not None:
            columns = {questions[qid]: field for field, qid in picked.items()}
        else:  # model down, guess from the titles
            columns = {t: k for t in questions.values() if (k := answer_keyword(t, dict.fromkeys(("zid", "name", "email"), ""))) is not None}
    users = await asyncio.gather(*(database.verify.get_verified_user_by_id(guild_id, int(u)) for u in pending))
    for user_id, user in zip(pending, users):
        if user is None:
            continue
        answers = verified_answers(user)
        time = times.get(user_id)
        record = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.%fZ") if time else ""}  # google's createTime format
        for title, keyword in columns.items():
            record[title] = answers[keyword]
        # form has no zid/name/email question, dont drop the answer, use our own column
        for keyword, title in (("zid", "zID"), ("name", "Name"), ("email", "Email")):
            if keyword not in columns.values():
                record[title] = answers[keyword]
        records.append(record)
    # same zid twice (form and check in button, or the form twice), keep the first
    seen: set[str] = set()
    unique = []
    for record in records:
        zid = record_zid(record)
        if zid in seen:
            continue
        if zid:  # rows without a zid are all kept
            seen.add(zid)
        unique.append(record)
    return unique
