import openpyxl

from cogs.society.rubric import _to_excel


def test_formulas_are_saved_as_text_and_phones_are_untouched():
    buffer = _to_excel([{"Name": '=HYPERLINK("http://example.invalid","x")', "Phone": "+61 400 000 000", "Paid": 5}])
    sheet = openpyxl.load_workbook(buffer).active
    assert sheet["A2"].data_type == "s" and sheet["A2"].value.startswith("'=")
    assert sheet["B2"].data_type == "s" and sheet["B2"].value == "+61 400 000 000"
    assert sheet["C2"].value == 5
