import openpyxl

from cogs.society.rubric import _to_excel


def test_formulas_are_saved_as_text_and_phones_are_untouched():
    buffer = _to_excel([{"Name": '=HYPERLINK("http://example.invalid","x")', "Phone": "+61 400 000 000", "Paid": 5}])
    sheet = openpyxl.load_workbook(buffer).active
    assert sheet["A2"].data_type == "s" and sheet["A2"].value.startswith("'=")
    assert sheet["B2"].data_type == "s" and sheet["B2"].value == "+61 400 000 000"
    assert sheet["C2"].value == 5


def test_report_money_is_currency_formatted():
    from decimal import Decimal
    from utils.society.arc_ie import MONEY
    from utils.society.report import report_sheet

    buffer = report_sheet([("Jan", Decimal("1234.5"), Decimal("20"))], [("Sales", Decimal("1234.5"))],
                          [("Food", Decimal("20"))], [("Food", Decimal("100"), Decimal("20"), Decimal("0"))], [])
    wb = openpyxl.load_workbook(buffer)
    monthly = wb["Monthly"]
    assert [c.number_format for c in monthly[2]] == ["General", MONEY, MONEY, MONEY]  # month, income, expenses, net
    assert monthly["B2"].value == 1234.5
    assert wb["Budget"]["B2"].number_format == MONEY and wb["Claims"]["A1"].value == "Status"
