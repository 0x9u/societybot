from datetime import date
from decimal import Decimal

import openpyxl

from database import Transaction
from utils.society.arc_ie import WEEKS, _arc, _plain, arc_period, o_week, week_of, week_ranges


def spend(day: date, amount: str, kind: str = "DR", category: str = "Equipment", description: str = "Thing", **kw):
    return Transaction(type=kind, date=day, amount=Decimal(amount), category=category, description=description, **kw)  # type: ignore[arg-type]


def test_o_week_matches_unsw():
    # O-Weeks from UNSW's calendar (2027 from its draft key dates)
    assert [o_week(y, 1) for y in (2022, 2023, 2024, 2025, 2026, 2027)] == [
        date(2022, 2, 7), date(2023, 2, 6), date(2024, 2, 5), date(2025, 2, 10), date(2026, 2, 9), date(2027, 2, 8)]
    assert (o_week(2026, 2), o_week(2026, 3)) == (date(2026, 5, 25), date(2026, 9, 7))
    assert (o_week(2024, 2), o_week(2024, 3)) == (date(2024, 5, 20), date(2024, 9, 2))
    assert arc_period(2026) == (date(2025, 9, 8), date(2026, 9, 7))


def test_week_of_groups_like_arcs_summary():
    t1 = o_week(2026, 1)  # Monday 9 Feb
    assert [week_of(date.fromordinal(t1.toordinal() + 7 * w)) for w in (0, 1, 2, 3, 9, 10, 11, 13, 14)] == [
        "O-Week", "Weeks 1-2", "Weeks 1-2", "Weeks 3-4", "Weeks 9-10", "Weeks 9-10",
        "StuVAC/Exam Period", "StuVAC/Exam Period", "Break (excl. O-Week)"]
    assert week_of(date(2026, 1, 5)) == "Break (excl. O-Week)"  # summer, after last year's Term 3
    # the ranges the formulas use cover every day exactly once
    ranges = week_ranges(2025, 2026)
    day = o_week(2025, 1)
    while day < o_week(2027, 1):
        assert sum(s <= day < e for rs in ranges.values() for s, e in rs) == 1, day
        day = date.fromordinal(day.toordinal() + 1)


def test_arc_workbook_covers_term_3_last_year_to_term_2():
    wb = openpyxl.load_workbook(_arc([
        spend(date(2025, 10, 1), "5.50"),                                       # last year's T3
        spend(date(2026, 3, 1), "20", description="=HYPERLINK(\"x\")", event_id="4242", gst_amount=Decimal("1.82")),  # T1
        spend(date(2026, 3, 2), "150", kind="CR", category="Arc Grants"),      # T1 income
        spend(date(2026, 8, 1), "9.99", category="Food/Non-Alcoholic Drinks"),  # T2 (its break counts too)
        spend(date(2026, 10, 1), "999"),                                       # this year's T3, next year's report
        spend(date(2025, 6, 1), "888"),                                        # before last year's T3
    ], 2026))
    assert wb.sheetnames == ["Introduction", "General Ledger T1", "General Ledger T2", "General Ledger T3", "Income & Expenditure"]
    t1, t2, t3 = wb["General Ledger T1"], wb["General Ledger T2"], wb["General Ledger T3"]
    assert t1["B3"].value == "FINANCIAL LEDGER - Term 1" and t1["B3"].fill.fgColor.rgb.endswith("004A42")
    assert t2["B3"].fill.fgColor.rgb.endswith("0728B5") and t3["B3"].fill.fgColor.rgb.endswith("E76C07")
    assert [t1.cell(12, c).value for c in range(2, 9)] == ["Date", "Item", "Description", "Paid by", "GST", "Cost", "Category"]
    # totals are formulas, so editing a ledger in excel updates them
    assert (t3["G13"].value, t3["B14"].value, t3["G14"].value, t3["H9"].value) == (5.5, "Total", "=SUM(G13:G13)", "=G14")
    assert (t1["C13"].value, t1["D13"].value, t1["F13"].value, t1["G13"].value) == ("'=HYPERLINK(\"x\")", "Event 4242", 1.82, 20)
    assert t1["F14"].value == "=SUM(F13:F13)"
    assert t1["C13"].alignment.wrap_text and t1["D13"].alignment.wrap_text
    assert (t1["R13"].value, t1["S13"].value, t1["S9"].value) == (150, "Arc Grants", "=R14")
    assert t2["H13"].value == "Food/Non-Alcoholic Drinks" and t2["B13"].value.date() == date(2026, 8, 1)
    assert {t.displayName for s in (t1, t2, t3) for t in s.tables.values()}.__len__() == 6  # each ledger is two tables

    summary = wb["Income & Expenditure"]
    assert summary["R4"].value == 2026 and summary["R7"].value == "=R6-R5"
    assert "B4:P4" in summary.merged_cells and all(summary.cell(4, c).border.bottom.style == "thin" for c in range(2, 20))
    assert summary["R5"].value == "='General Ledger T1'!G14+'General Ledger T2'!G14+'General Ledger T3'!G14"
    assert wb.calculation.fullCalcOnLoad
    sections = {summary.cell(r, 2).value: r for r in range(1, 120) if str(summary.cell(r, 2).value).startswith("Summary")}
    assert list(sections) == ["Summary - Expenses by Category", "Summary - Income by Category",
                              "Summary - Expenses by Week", "Summary - Income by Week"]
    assert summary["B12"].value == "Food/Non-Alcoholic Drinks"
    assert summary["C12"].value.startswith("=SUMIFS('General Ledger T1'!$G$13:$G$13,'General Ledger T1'!$H$13:$H$13,B12)+")
    week_start = sections["Summary - Expenses by Week"] + 2
    assert [summary.cell(r, 2).value for r in range(week_start, week_start + len(WEEKS))] == WEEKS
    assert '">="&DATE(' in summary.cell(week_start, 3).value
    assert summary.cell(week_start + len(WEEKS), 3).value == f"=SUM(C{week_start}:C{week_start + len(WEEKS) - 1})"
    assert len(summary._charts) == 4
    for chart in summary._charts:  # axes shown and titled, no legend
        assert chart.x_axis.delete is False and chart.y_axis.delete is False and chart.legend is None
        assert chart.x_axis.title is not None and chart.y_axis.title is not None
        assert (chart.layout or chart.plot_area.layout).manualLayout.y == 0.2  # padding for the title survives the save


def test_plain_workbook_is_one_ledger():
    wb = openpyxl.load_workbook(_plain([spend(date(2026, 3, 1), "20"), spend(date(2026, 3, 2), "5", kind="CR", category="Sales")],
                                       "Femsoc (Event 4242)", 2026, "year ended 31 December 2026"))
    assert wb.sheetnames == ["General Ledger", "Income & Expenditure"]
    ledger, summary = wb["General Ledger"], wb["Income & Expenditure"]
    assert ledger["B3"].value == "FINANCIAL LEDGER - Femsoc (Event 4242)" and ledger["G13"].value == 20
    assert summary["B9"].value == "Femsoc (Event 4242), year ended 31 December 2026"
    assert (summary["R5"].value, summary["R6"].value) == ("='General Ledger'!G14", "='General Ledger'!R14")


def test_empty_ledgers_still_open():
    wb = openpyxl.load_workbook(_arc([], 2026))
    # a blank row keeps each table valid and its total sums to 0
    assert wb["General Ledger T1"]["G14"].value == "=SUM(G13:G13)" and wb["General Ledger T1"]["B13"].value is None
