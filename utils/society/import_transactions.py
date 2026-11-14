"""Reads transactions from an uploaded CSV or XLSX, one row per receipt."""
import csv
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import openpyxl

from database import Transaction
from modals.society.transaction_form import EXPENSE_CATEGORY_LABELS, INCOME_CATEGORY_LABELS, parse_date

MAX_ROWS = 1000
REQUIRED = ("date", "type", "cost", "category")
COLUMNS = ("Date", "Type", "Item", "Description", "Qty", "Cost", "Category", "Paid by", "Portfolio", "Event_ID")
TYPES = {"expense": "DR", "dr": "DR", "debit": "DR", "income": "CR", "cr": "CR", "credit": "CR"}


def _header(name: object) -> str:
    # "Event_ID", "event id", "Paid By" all match
    return str(name or "").strip().lower().replace("_", " ")


def read_rows(filename: str, data: bytes) -> list[tuple[int, dict[str, object]]]:
    """(spreadsheet row number, {lowercased header: value}) for each non-blank row."""
    if filename.lower().endswith(".xlsx"):
        sheet = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
        rows = [list(r) for r in sheet.iter_rows(values_only=True)]
    else:
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    if not rows:
        return []
    headers = [_header(h) for h in rows[0]]
    return [(number, {h: v for h, v in zip(headers, row) if h}) for number, row in enumerate(rows[1:], 2)
            if any(v not in (None, "") for v in row)]


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def parse_row(row: dict[str, object]) -> Transaction | str:
    """The transaction, or what's wrong with the row."""
    if missing := [c for c in REQUIRED if not _text(row.get(c))]:
        return f"missing {', '.join(missing)}"

    kind = TYPES.get(_text(row["type"]).lower())
    if kind is None:
        return f"type must be Expense or Income, not {_text(row['type'])!r}"

    raw = row["date"]
    try:
        day = raw.date() if isinstance(raw, datetime) else raw if isinstance(raw, date) else parse_date(_text(raw))
    except (ValueError, OverflowError):
        return f"date {_text(raw)!r} isn't a date"

    try:
        cost = Decimal(_text(row["cost"]).replace("$", "").replace(",", "")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return f"cost {_text(row['cost'])!r} isn't a dollar amount"
    if not cost.is_finite() or cost <= 0:
        return "cost must be more than $0"

    labels = EXPENSE_CATEGORY_LABELS if kind == "DR" else INCOME_CATEGORY_LABELS
    category = next((c for c in labels if c.lower() == _text(row["category"]).lower()), None)
    if category is None:
        return f"category {_text(row['category'])!r} isn't one of: {', '.join(labels)}"

    qty = _text(row.get("qty"))
    if qty and not (qty.removesuffix(".0").isdecimal() and int(qty.removesuffix(".0")) > 0):
        return f"qty {qty!r} must be a whole number"
    item, description = _text(row.get("item")), _text(row.get("description"))
    if not item and not description:
        return "needs an item or description"
    text = " - ".join(p for p in (item, description) if p)
    if qty and int(qty.removesuffix(".0")) > 1:
        text = f"{qty.removesuffix('.0')} x {text}"

    event_id = _text(row.get("event id")).removesuffix(".0") or None  # excel stores 4242 as 4242.0
    if event_id is not None and not event_id.isdecimal():
        return f"Event_ID {event_id!r} must be a number"

    return Transaction(type=kind, date=day, amount=cost, category=category, description=text[:200],  # type: ignore[arg-type]
                       person=_text(row.get("paid by"))[:50] or None, portfolio=_text(row.get("portfolio")).lower() or None,
                       event_id=str(int(event_id)) if event_id else None)


def parse_transactions(filename: str, data: bytes) -> tuple[list[tuple[int, Transaction]], list[str]]:
    """((row number, transaction) for each good row, errors). Row numbers match the spreadsheet, header is row 1."""
    rows = read_rows(filename, data)
    if len(rows) > MAX_ROWS:
        return [], [f"Too many rows ({len(rows)}), import at most {MAX_ROWS} at a time."]
    transactions: list[tuple[int, Transaction]] = []
    errors: list[str] = []
    for number, row in rows:
        result = parse_row(row)
        if isinstance(result, str):
            errors.append(f"Row {number}: {result}")
        else:
            transactions.append((number, result))
    return transactions, errors
