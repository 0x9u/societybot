import io
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import openpyxl

from cogs.society.transactions import Transactions
from database import SocietyConfig, database
from database.society import sydney_today
from tests.society.harness import FakeInteraction, invoke
from utils.society.import_transactions import parse_transactions

HEADER = "Date,Type,Item,Description,Qty,Cost,Category,Paid by,Portfolio,Event_ID\n"


def csv_rows(*rows: str) -> bytes:
    return (HEADER + "\n".join(rows)).encode()


def test_parses_csv_rows():
    rows, errors = parse_transactions("t.csv", csv_rows(
        "3/03/2026,Expense,Pizza,Games night,2,$45.90,food/non-alcoholic drinks,Ash,,4242",
        "",  # blank rows are skipped but still counted for row numbers
        "2026-03-04,income,Tickets,,,\"1,200\",Sales,,Events,"))
    assert errors == []
    (n1, pizza), (n2, tickets) = rows
    assert (n1, n2) == (2, 4)
    assert (pizza.type, pizza.date, pizza.amount, pizza.category) == ("DR", date(2026, 3, 3), Decimal("45.90"), "Food/Non-Alcoholic Drinks")
    assert (pizza.description, pizza.person, pizza.event_id) == ("2 x Pizza - Games night", "Ash", "4242")
    assert (tickets.type, tickets.amount, tickets.portfolio, tickets.event_id) == ("CR", Decimal("1200.00"), "events", None)


def test_reports_every_bad_row():
    _, errors = parse_transactions("t.csv", csv_rows(
        ",Expense,Pizza,,,5,Equipment,,,",
        "3/03/2026,Refund,Pizza,,,5,Equipment,,,",
        "3/03/2026,Expense,Pizza,,,free,Equipment,,,",
        "3/03/2026,Expense,Pizza,,,-5,Equipment,,,",
        "3/03/2026,Expense,Pizza,,,5,Arc Grants,,,",
        "3/03/2026,Expense,Pizza,,1.5,5,Equipment,,,",
        "3/03/2026,Expense,,,,5,Equipment,,,",
        "3/03/2026,Expense,Pizza,,,5,Equipment,,,abc",
        "soon,Expense,Pizza,,,5,Equipment,,,"))
    assert [e.split(":")[0] for e in errors] == [f"Row {n}" for n in range(2, 11)]
    assert "missing date" in errors[0] and "Expense or Income" in errors[1] and "isn't a dollar amount" in errors[2]
    assert "more than $0" in errors[3] and "isn't one of" in errors[4] and "whole number" in errors[5]
    assert "item or description" in errors[6] and "must be a number" in errors[7] and "isn't a date" in errors[8]


def test_parses_xlsx_with_real_dates_and_numbers():
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Date", "Type", "Item", "Cost", "Category", "Event ID"])
    ws.append([datetime(2026, 3, 3), "Expense", "Projector", 12.5, "Equipment", 4242])
    buf = io.BytesIO()
    wb.save(buf)
    (_, t), = parse_transactions("t.xlsx", buf.getvalue())[0]
    assert (t.date, t.amount, t.event_id, t.description) == (date(2026, 3, 3), Decimal("12.50"), "4242", "Projector")


def upload(data: bytes, filename: str = "ledger.csv"):
    async def read():
        return data
    return SimpleNamespace(filename=filename, size=len(data), read=read)


async def test_import_command(soc):
    cog = Transactions(soc.bot)  # one per bot, it registers a context menu
    await database.society.update_by_id(soc.guild.id, SocietyConfig(_id=soc.guild.id), upsert=True)
    await database.society.prepare_event(soc.guild.id, "4242", None)
    today = sydney_today()
    day = today.strftime("%d/%m/%Y")
    good = csv_rows(f"{day},Expense,Pizza,,,45.90,Food/Non-Alcoholic Drinks,Ash,,4242",
                    f"{day},Income,Grant,,,150,Arc Grants,,,")

    # rows outside this financial year, future dates, unprepared events and missing portfolios import nothing
    last_year = date(today.year - 1, 6, 1).strftime("%d/%m/%Y")
    bad = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_transactions, bad, file=upload(csv_rows(
        f"{last_year},Expense,Old,,,5,Equipment,,,",
        f"{(today + timedelta(days=2)).strftime('%d/%m/%Y')},Expense,Later,,,5,Equipment,,,",
        f"{day},Expense,Pizza,,,5,Equipment,,,999",
        f"{day},Expense,Pizza,,,5,Equipment,,nope,")))
    assert "Nothing was imported" in bad.text()
    assert all(f"Row {n}" in bad.text() for n in (2, 3, 4, 5)) and "/event prepare 999" in bad.text()
    assert (await database.society.get_by_id(soc.guild.id)).transactions == {}  # type: ignore[union-attr]

    cancelled = FakeInteraction(soc.bot, soc.exec, press=["Cancel"])
    await invoke(cog.import_transactions, cancelled, file=upload(good))
    assert (await database.society.get_by_id(soc.guild.id)).transactions == {}  # type: ignore[union-attr]

    itx = FakeInteraction(soc.bot, soc.exec, press=["Import 2"])
    await invoke(cog.import_transactions, itx, file=upload(good))
    assert "Expenses: $45.90" in itx.text() and "Imported 2 transactions" in itx.text()
    society = await database.society.get_by_id(soc.guild.id)
    assert society is not None and len(society.transactions) == 2
    pizza = next(t for t in society.transactions.values() if t.type == "DR")
    assert society.event_transactions["4242"] == [pizza.id] and pizza.receipt_id is None
    assert len(society.ledger_transactions) == 1  # the event's expense waits for /event commit

    wrong = FakeInteraction(soc.bot, soc.exec)
    await invoke(cog.import_transactions, wrong, file=upload(b"x", "ledger.pdf"))
    assert ".csv or .xlsx" in wrong.text()


def test_nan_and_unicode_digits_are_row_errors():
    rows = b"Date,Type,Cost,Category,Qty,Event_ID\n1/3/2026,expense,nan,Equipment,,\n1/3/2026,expense,5,Equipment,\xc2\xb2,\n"
    _, errors = parse_transactions("x.csv", rows)
    assert len(errors) == 2
