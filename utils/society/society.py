from discord import app_commands, Interaction
from discord.ext import commands

import pandas as pd
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font, Alignment

from database import database, Transaction, SocietyConfig, VerifiedUser
from utils.embeds import error_embed
from utils.society.google import fetch_form_responses
from utils.email import ZID_REGEX, UNSW_EMAIL_REGEX
from utils.spreadsheets import no_formulas
import io
from decimal import Decimal

import asyncio

import zipfile
from collections import defaultdict, deque

COLS = ["date", "category", "description", "gst_amount", "amount"]
DISPLAY_COLS = ["Date", "Category", "Description", "GST Amount", "Amount"]
# header takes up 3 rows
# 1 row for income and expense label
# 1 row for headers, so start at 6
HEADER_ROW = 5
DATA_START = HEADER_ROW + 1


def prepare_first(event_id: str) -> str:
    return f"You need to run `/event prepare {event_id}` first"


async def prepared_society(interaction: Interaction, event_id: str) -> SocietyConfig | None:
    assert interaction.guild is not None
    society = await database.society.get_by_id(interaction.guild.id)
    if society is None or event_id not in society.event_transactions:
        await interaction.followup.send(embed=error_embed(prepare_first(event_id)))
        return None
    return society

def __to_row(t: Transaction) -> dict:
    return {
        "date": t.date,
        "category": t.category,
        "description": t.description,
        "gst_amount": float(t.gst_amount),
        "amount": float(t.amount),
    }

def __export_income_and_expenditure_spreadsheet(
    transactions: list[Transaction],
    name: str,
    financial_year_end: tuple[int, int],
    financial_year: int
    ) -> io.BytesIO:
    
    buffer = io.BytesIO()
    
    income_transactions = no_formulas(pd.DataFrame(
        [ __to_row(t) for t in transactions if t.type == "CR" ],
        columns=COLS
        ))
    expense_transactions = no_formulas(pd.DataFrame(
        [ __to_row(t) for t in transactions if t.type == "DR" ],
        columns=COLS
        ))
    
    # + 2 since 1 indexed and need to include headers
    max_rows = max(len(income_transactions), len(expense_transactions)) + DATA_START
    ncols = 2 * len(COLS)
    income_cols_offset = len(COLS)
    income_transactions.columns = DISPLAY_COLS
    expense_transactions.columns = DISPLAY_COLS
            
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        income_transactions.to_excel(writer,
                                     sheet_name="Income and Expenditure", index=False, startrow=4)
        expense_transactions.to_excel(writer,
                                      sheet_name="Income and Expenditure", index=False, startrow=4,
                                      startcol=income_cols_offset)
        
        
        sheet = writer.sheets["Income and Expenditure"]
        sheet["A1"] = (
            f"{name}"
            f"\nIncome and Expenditure Statement"
            f"\nfor year ended {financial_year_end[1]} {financial_year_end[0]} {financial_year}")
        
        sheet["A1"].font = Font(bold=True)
        sheet["A1"].alignment = Alignment(horizontal="center", wrap_text=True)
        sheet.merge_cells(f"A1:{get_column_letter(ncols)}3")
        
        sheet["A4"] = "Income"
        sheet["A4"].font = Font(bold=True)
        sheet.merge_cells(f"A4:{get_column_letter(income_cols_offset)}4")
        
        sheet[f"{get_column_letter(income_cols_offset+1)}4"] = "Expenses"
        sheet[f"{get_column_letter(income_cols_offset+1)}4"].font = Font(bold=True)
        sheet.merge_cells(f"{get_column_letter(income_cols_offset+1)}4:{get_column_letter(ncols)}4")
        
        income_total_label_index = f"A{max_rows}"
        income_total_index = f"{get_column_letter(income_cols_offset)}{max_rows}"
        
        sheet[income_total_label_index] = "Total"
        sheet[income_total_label_index].font = Font(bold=True)
        sheet[income_total_label_index].alignment = Alignment(horizontal="right")
        sheet.merge_cells(f"B{max_rows}:{get_column_letter(income_cols_offset-1)}{max_rows}")
        sheet[income_total_index] = f"=SUM({get_column_letter(income_cols_offset)}{DATA_START}:{get_column_letter(income_cols_offset)}{max_rows-1})"
        
        expenses_total_label_index = f"{get_column_letter(income_cols_offset+1)}{max_rows}"
        expenses_total_index = f"{get_column_letter(ncols)}{max_rows}"

        sheet[expenses_total_label_index] = "Total"
        sheet[expenses_total_label_index].font = Font(bold=True)
        sheet[expenses_total_label_index].alignment = Alignment(horizontal="right")
        sheet.merge_cells(f"{get_column_letter(income_cols_offset+2)}{max_rows}:{get_column_letter(ncols-1)}{max_rows}")
        sheet[expenses_total_index] = f"=SUM({get_column_letter(ncols)}{DATA_START}:{get_column_letter(ncols)}{max_rows-1})"
        
        for row in range(DATA_START, max_rows):
            sheet[f"A{row}"].number_format = "DD/MM/YYYY"
            sheet[f"{get_column_letter(income_cols_offset+1)}{row}"].number_format = "DD/MM/YYYY"
        
        for col in (get_column_letter(income_cols_offset-1), get_column_letter(income_cols_offset),
                    get_column_letter(ncols-1), get_column_letter(ncols)):
            for row in range(DATA_START, max_rows + 1):
                # 0 padding cost
                sheet[f"{col}{row}"].number_format = '"$"#,##0.00'
    
    buffer.seek(0)
    return buffer

async def export_income_and_expenditure_spreadsheet(
    transactions: list[Transaction],
    name: str,
    financial_year_end: tuple[int, int],
    financial_year: int
    ) -> io.BytesIO:
    return await asyncio.to_thread(
        __export_income_and_expenditure_spreadsheet, transactions, name, financial_year_end, financial_year)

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
                "Link must be in the form of `https://docs.google.com/forms/d/...`")
        # .../d/<id>/edit?usp=sharing, .../d/e/<id>/viewform -> <id>
        value = value.removeprefix("https://docs.google.com/forms/d/").removeprefix("e/").split("/")[0].split("?")[0]
        if not value:
            raise commands.BadArgument(
                "Link must be in the form of `https://docs.google.com/forms/d/...`")

        return value


type FormIDInput = app_commands.Transform[str, FormIDTransformer]

class PortfolioTransformer(app_commands.Transformer):
    async def transform(self, interaction: Interaction, value: str | None):
        if value is None:
            return None

        return value.lower()

type PortfolioInput = app_commands.Transform[str, PortfolioTransformer]

type PortfolioOptionalInput = app_commands.Transform[str | None, PortfolioTransformer]


recent_event_ids: dict[int, deque[tuple[str, str]]] = defaultdict(lambda: deque(maxlen=25))

async def event_id_autocomplete(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    if interaction.guild_id is None:
        return []
    history = recent_event_ids[interaction.guild_id]
    return [app_commands.Choice(name=event_name[:100], value=event_id) for event_name, event_id in history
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
        return f"Society owes **{person}** ${amount:.2f}"
    if amount < 0:
        return f"**{person}** owes society ${-amount:.2f}"
    return f"**{person}** is settled"

def parse_zids(records: list[dict[str, str]]) -> tuple[set[str], int]:
    valid: set[str] = set()
    invalid = 0
    for record in records:
        # "Full name (as on zID)" mentions zid too, so take the zid column whose answer is a zid
        zid = next((z for k, v in record.items() if "zid" in k.lower() and ZID_REGEX.match(z := v.strip().lower())), "")
        if ZID_REGEX.match(zid):
            valid.add(zid)
        else:
            invalid += 1
    return valid, invalid

async def verified_zids(guild_id: int) -> set[str]:
    config = await database.verify.get_by_id(guild_id)
    if config is None:
        return set()
    emails = [u.email.lower() for u in config.verified_users]
    return {e.split("@")[0] for e in emails if UNSW_EMAIL_REGEX.match(e) and ZID_REGEX.match(e.split("@")[0])}

def verified_answers(user: VerifiedUser) -> dict[str, str]:
    email = user.email.lower()
    local = email.split("@")[0]
    zid = local if UNSW_EMAIL_REGEX.match(email) and ZID_REGEX.match(local) else ""
    return {"zid": zid, "name": user.name, "email": user.email}

def event_form_id(society: SocietyConfig, event_key: str) -> str | None:
    return society.agm_form_id if event_key == "agm" else society.form_id_lookup.get(event_key)

async def attendance_records(guild_id: int, society: SocietyConfig, event_key: str) -> list[dict[str, str]]:
    # check-ins that reached the form are already in its responses
    form_id = event_form_id(society, event_key)
    records = await fetch_form_responses(form_id) if form_id else []
    pending = [int(u) for u, submitted in society.reaction_attendance.get(event_key, {}).items() if not submitted]
    for user_id in pending:
        user = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if user is None:
            continue
        answers = verified_answers(user)
        records.append({"timestamp": "", "zID": answers["zid"], "Name": answers["name"],
                        "Email": answers["email"], "Source": "Discord reaction"})
    return records
