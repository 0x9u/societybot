"""Income & Expenditure workbooks laid out like Arc's re-affiliation ledger: styled term ledgers plus a summary
sheet with charts. The Arc one covers Term 3 last year to the end of Term 2, the plain one is a single ledger.
Totals and summaries are formulas, so editing a ledger in Excel updates them."""
import asyncio
import io
from dataclasses import dataclass
from datetime import date, timedelta

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.worksheet import Worksheet

from database import Transaction
from modals.society.transaction_form import EXPENSE_CATEGORY_LABELS, INCOME_CATEGORY_LABELS
from utils.spreadsheets import no_formula

MONEY, DAY = '"$"#,##0.00', "d/mm/yyyy"
HEADERS = ["Date", "Item", "Description", "Paid by", "GST", "Cost", "Category"]
DATE, GST, COST, CATEGORY = 0, 4, 5, 6  # offsets into HEADERS
EXPENSE_COL, INCOME_COL = 2, 13  # B and M, like Arc's sheet
HEADER_ROW = 12
TEAL, BLUE, ORANGE = "004A42", "0728B5", "E76C07"  # Arc's colours for T1, T2, T3 (and the summary)
WIDTHS = (13.5, 30, 25, 13.5, 11.5, 11.5, 24)
WEEKS = ["O-Week", "Weeks 1-2", "Weeks 3-4", "Weeks 5-6", "Weeks 7-8", "Weeks 9-10", "StuVAC/Exam Period", "Break (excl. O-Week)"]


def o_week(year: int, term: int) -> date:
    # T1 O-Week is the first Monday from 5 Feb (true 2022-2027), each later term starts 15 weeks after the last
    # shortcut: UNSW moves to flex-semesters in 2028, redo this from their calendar then
    feb5 = date(year, 2, 5)
    return feb5 + timedelta(days=-feb5.weekday() % 7, weeks=15 * (term - 1))


def week_ranges(first_year: int, last_year: int) -> dict[str, list[tuple[date, date]]]:
    """[start, end) date ranges making up each part of the term, for terms from first_year to last_year."""
    starts = [o_week(y, t) for y in range(first_year, last_year + 1) for t in (1, 2, 3)] + [o_week(last_year + 1, 1)]
    ranges: dict[str, list[tuple[date, date]]] = {w: [] for w in WEEKS}
    for start, following in zip(starts, starts[1:]):
        def week(n: int) -> date:
            return start + timedelta(weeks=n)
        ranges[WEEKS[0]].append((start, week(1)))
        for pair in range(1, 6):
            ranges[WEEKS[pair]].append((week(2 * pair - 1), week(2 * pair + 1)))
        # shortcut: exams take weeks 11-13 and the rest is break; exact exam dates shift a few days each term
        ranges[WEEKS[6]].append((week(11), week(14)))
        ranges[WEEKS[7]].append((week(14), following))
    return ranges


def week_of(day: date) -> str:
    return next(w for w, rs in week_ranges(day.year - 1, day.year).items() if any(s <= day < e for s, e in rs))


def arc_period(year: int) -> tuple[date, date]:
    """Arc's re-affiliation ledger runs from Term 3 last year to the end of Term 2 (this year's Term 3 starts)."""
    return o_week(year - 1, 3), o_week(year, 3)


@dataclass
class Ledger:
    title: str   # sheet name
    term: str    # shown in the heading
    colour: str
    transactions: list[Transaction]


@dataclass
class Written:
    """Where a ledger's tables landed, for the summary's formulas."""
    sheet: str
    rows: dict[str, tuple[int, int]]  # "DR"/"CR" -> (first, last) data row
    totals: dict[str, int]            # "DR"/"CR" -> total row

    def column(self, kind: str, offset: int) -> str:
        col = get_column_letter((EXPENSE_COL if kind == "DR" else INCOME_COL) + offset)
        first, last = self.rows[kind]
        return f"'{self.sheet}'!${col}${first}:${col}${last}"

    def total(self, kind: str) -> str:
        col = get_column_letter((EXPENSE_COL if kind == "DR" else INCOME_COL) + COST)
        return f"'{self.sheet}'!{col}{self.totals[kind]}"


def _fill(colour: str) -> PatternFill:
    return PatternFill("solid", fgColor=colour)


def _banner(ws: Worksheet, cells: str, text: str, colour: str, size: int):
    ws.merge_cells(cells)
    cell = ws[cells.split(":")[0]]
    cell.value, cell.fill = text, _fill(colour)
    cell.font = Font(bold=True, size=size, color="FFFFFF")
    cell.alignment = Alignment(horizontal="center", vertical="center")
    cell.border = Border(bottom=Side(style="medium"))


def _header(ws: Worksheet, row: int, col: int, names: list[str], colour: str):
    for offset, name in enumerate(names):
        cell = ws.cell(row, col + offset, name)
        cell.font, cell.fill = Font(bold=True, size=14, color="FFFFFF"), _fill(colour)
        cell.alignment = Alignment(horizontal="left")


def _table(ws: Worksheet, first: str, last: str):
    # a table name must be unique in the workbook, its cells are already written
    assert ws.parent is not None
    table = Table(displayName=f"T{len(ws.parent.sheetnames)}_{first}", ref=f"{first}:{last}")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight19", showRowStripes=True)
    ws.add_table(table)


def _description(t: Transaction) -> str:
    return f"Event {t.event_id}" if t.event_id else (t.portfolio or "").title()


def _ledger(wb: Workbook, ledger: Ledger, note: str) -> Written:
    ws = wb.create_sheet(ledger.title)
    _banner(ws, "B3:S3", f"FINANCIAL LEDGER - {ledger.term}", ledger.colour, 30)
    ws.row_dimensions[3].height = 40
    ws.merge_cells("B5:S5")
    ws["B5"].value, ws["B5"].font = note, Font(size=13)
    ws["B5"].alignment = Alignment(horizontal="center", wrap_text=True)
    ws.row_dimensions[5].height = 36
    for cells, label in (("B7:J7", "EXPENSES"), ("L7:S7", "INCOME")):
        ws.merge_cells(cells)
        first = ws[cells.split(":")[0]]
        first.value, first.font, first.alignment = label, Font(bold=True, size=25), Alignment(horizontal="center")

    written = Written(ledger.title, {}, {})
    for col, kind, label in ((EXPENSE_COL, "DR", "Total Expenses"), (INCOME_COL, "CR", "Total Income")):
        rows = sorted(t for t in ledger.transactions if t.type == kind)
        _header(ws, HEADER_ROW, col, HEADERS, ledger.colour)
        for row, t in enumerate(rows, HEADER_ROW + 1):
            values = [t.date, no_formula(t.description), _description(t), no_formula(t.person),
                      float(t.gst_amount), float(t.amount), t.category]
            for offset, value in enumerate(values):
                ws.cell(row, col + offset, value).alignment = Alignment(vertical="top", wrap_text=offset in (1, 2))  # Item, Description
            ws.cell(row, col + DATE).number_format = DAY
            ws.cell(row, col + GST).number_format = ws.cell(row, col + COST).number_format = MONEY
        last = HEADER_ROW + max(len(rows), 1)  # a table needs a row under its header, even an empty one
        _table(ws, f"{get_column_letter(col)}{HEADER_ROW}", f"{get_column_letter(col + CATEGORY)}{last}")
        written.rows[kind], written.totals[kind] = (HEADER_ROW + 1, last), last + 1

        ws.cell(last + 1, col, "Total").font = Font(bold=True)
        for offset in (GST, COST):
            letter = get_column_letter(col + offset)
            total = ws.cell(last + 1, col + offset, f"=SUM({letter}{HEADER_ROW + 1}:{letter}{last})")
            total.number_format, total.font = MONEY, Font(bold=True)
        ws.cell(9, col, label).font = Font(bold=True)
        top = ws.cell(9, col + CATEGORY, f"={get_column_letter(col + COST)}{last + 1}")  # like Arc's H9/S9
        top.number_format, top.font = MONEY, Font(size=12)

    for offset, width in enumerate(WIDTHS):
        ws.column_dimensions[get_column_letter(EXPENSE_COL + offset)].width = width
        ws.column_dimensions[get_column_letter(INCOME_COL + offset)].width = width
    ws.column_dimensions["I"].width = ws.column_dimensions["T"].width = 2.7
    ws.column_dimensions["K"].width, ws.column_dimensions["L"].width = 0.8, 11.2
    return written


def _summary(ws: Worksheet, row: int, title: str, rows: list[tuple[str, str]], axis: str) -> int:
    """A summary table of (label, formula) with its chart beside it, returns the row the next one starts on."""
    ws.cell(row, 2, title).font = Font(size=16)
    _header(ws, row + 1, 2, [axis, "Amount"], TEAL)
    for i, (name, formula) in enumerate(rows, row + 2):
        ws.cell(i, 2, name)
        ws.cell(i, 3, formula).number_format = MONEY
    last = row + 1 + len(rows)
    _table(ws, f"B{row + 1}", f"C{last}")
    ws.cell(last + 1, 2, "Total").font = Font(bold=True)
    total = ws.cell(last + 1, 3, f"=SUM(C{row + 2}:C{last})")
    total.number_format, total.font = MONEY, Font(bold=True)

    chart = BarChart()
    chart.type, chart.title, chart.varyColors = "bar", title, False
    chart.add_data(Reference(ws, min_col=3, min_row=row + 1, max_row=last), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=2, min_row=row + 2, max_row=last))
    chart.series[0].graphicalProperties = GraphicalProperties(solidFill=TEAL)
    chart.x_axis.title, chart.y_axis.title = axis, "Amount"
    chart.x_axis.delete = chart.y_axis.delete = False  # openpyxl hides both axes by default
    chart.y_axis.numFmt = MONEY
    chart.legend = None  # one series, the title says what it is
    # pin the plot (with its tick labels) inside the frame so the title and axis titles get their own space (openpyxl writes chart.layout onto the plot area)
    chart.layout = Layout(ManualLayout(layoutTarget="outer", xMode="edge", yMode="edge", x=0.1, y=0.2, w=0.86, h=0.62))
    chart.width, chart.height = 16, max(9, 0.6 * (len(rows) + 6))
    ws.add_chart(chart, f"F{row}")
    return max(last + 4, row + int(chart.height / 0.5) + 2)  # rows are ~0.5cm, keep charts from overlapping


def _date(d: date) -> str:
    return f"DATE({d.year},{d.month},{d.day})"


def _report(wb: Workbook, transactions: list[Transaction], ledgers: list[Written], year: int, subtitle: str | None):
    ws = wb.create_sheet("Income & Expenditure")
    _banner(ws, "B3:S3", "Income & Expenditure Report", TEAL, 30)
    ws.row_dimensions[3].height = 40
    ws["B4"].value, ws["B4"].font = "Overview", Font(bold=True, size=16)
    ws["Q4"].value, ws["Q4"].font = "YEAR:", Font(bold=True)
    ws.merge_cells("B4:P4")
    ws.merge_cells("R4:S4")
    ws["R4"].value, ws["R4"].font, ws["R4"].alignment = year, Font(bold=True), Alignment(horizontal="center")
    for col in range(2, 20):  # one black rule under the whole overview heading
        ws.cell(4, col).border = Border(bottom=Side(style="thin", color="000000"))

    for row, label, formula in ((5, "Total Expenses", "+".join(w.total("DR") for w in ledgers)),
                                (6, "Total Income", "+".join(w.total("CR") for w in ledgers)),
                                (7, "Balance Total:", "R6-R5")):
        ws.cell(row, 2, label).font = Font(bold=True)
        ws.merge_cells(f"R{row}:S{row}")
        cell = ws.cell(row, 18, "=" + formula)
        cell.number_format, cell.alignment = MONEY, Alignment(horizontal="center")
    if subtitle:
        ws["B9"] = subtitle

    def by_category(kind: str, labels: list[str], first_row: int) -> list[tuple[str, str]]:
        # a category Arc doesn't list still gets a row, so the summary adds up to the total
        names = list(dict.fromkeys(labels + [t.category for t in transactions if t.type == kind]))
        return [(name, "=" + "+".join(f"SUMIFS({w.column(kind, COST)},{w.column(kind, CATEGORY)},B{i})" for w in ledgers))
                for i, name in enumerate(names, first_row)]

    years = [t.date.year for t in transactions] or [year]
    ranges = week_ranges(min(years) - 1, max(years))

    def by_week(kind: str) -> list[tuple[str, str]]:
        def part(w: Written, start: date, end: date) -> str:
            dates = w.column(kind, DATE)
            return f'SUMIFS({w.column(kind, COST)},{dates},">="&{_date(start)},{dates},"<"&{_date(end)})'
        return [(week, "=" + "+".join(part(w, s, e) for w in ledgers for s, e in ranges[week])) for week in WEEKS]

    row = 10
    for title, kind, axis in (("Summary - Expenses by Category", "DR", "Category"), ("Summary - Income by Category", "CR", "Category"),
                              ("Summary - Expenses by Week", "DR", "Week"), ("Summary - Income by Week", "CR", "Week")):
        labels = EXPENSE_CATEGORY_LABELS if kind == "DR" else INCOME_CATEGORY_LABELS
        rows = by_category(kind, labels, row + 2) if axis == "Category" else by_week(kind)
        row = _summary(ws, row, title, rows, axis)
    ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 30, 14


def _save(wb: Workbook) -> io.BytesIO:
    # no cached results in the file, so spreadsheet apps work every formula out when it's opened
    wb.calculation = CalcProperties(fullCalcOnLoad=True)
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer


def _arc(transactions: list[Transaction], year: int) -> io.BytesIO:
    wb = Workbook()
    intro = wb.active
    assert intro is not None
    intro.title = "Introduction"
    intro.merge_cells("B2:X34")
    intro["B2"].value = (f"ARC Clubs Income & Expenditure Ledger {year}\n\nSubmit this document along with a bank statement "
                         "covering the start of Term 3 last year to the end of Term 2 this year, as part of your club's "
                         "re-affiliation application in Term 3.\n\nEach term's General Ledger fills in the summary on the "
                         "'Income & Expenditure' sheet.")
    intro["B2"].font = Font(size=20)
    intro["B2"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    t3, t1, t2, end = o_week(year - 1, 3), o_week(year, 1), o_week(year, 2), o_week(year, 3)
    within = [t for t in transactions if t3 <= t.date < end]
    note = "Individual expenses and income 'by receipt' from {}, dated as they show on the bank statement."
    written = [_ledger(wb, ledger, note.format(f"{ledger.term} last year" if ledger.colour == ORANGE else ledger.term))
               for ledger in (Ledger("General Ledger T1", "Term 1", TEAL, [t for t in within if t1 <= t.date < t2]),
                              Ledger("General Ledger T2", "Term 2", BLUE, [t for t in within if t2 <= t.date]),
                              Ledger("General Ledger T3", "Term 3", ORANGE, [t for t in within if t.date < t1]))]
    _report(wb, within, written, year, None)
    return _save(wb)


def _plain(transactions: list[Transaction], name: str, year: int, period: str) -> io.BytesIO:
    wb = Workbook()
    default = wb.active
    assert default is not None
    wb.remove(default)
    written = _ledger(wb, Ledger("General Ledger", name, TEAL, transactions),
                      f"Individual expenses and income 'by receipt' for {name}, {period}.")
    _report(wb, transactions, [written], year, f"{name}, {period}")
    return _save(wb)


async def arc_ie_spreadsheet(transactions: list[Transaction], year: int) -> io.BytesIO:
    """Only transactions from Term 3 last year to the end of Term 2 are included, see `arc_period`."""
    return await asyncio.to_thread(_arc, transactions, year)


async def ie_spreadsheet(transactions: list[Transaction], name: str, year: int, period: str) -> io.BytesIO:
    return await asyncio.to_thread(_plain, transactions, name, year, period)
