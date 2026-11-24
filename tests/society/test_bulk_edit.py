from datetime import date, timedelta
from decimal import Decimal

from database import Transaction
from database.society import sydney_today
from modals.society.bulk_edit_form import to_bulk_edit_text, parse_bulk_edit


def sample():
    return [Transaction(type="DR", amount="40", gst_amount="3.64", date=date(2026, 3, 1), category="Equipment",
                        description="Speakers | cables", person="Ash", receipt_id="r", portfolio="events"),
            Transaction(type="CR", amount="12.5", date=date(2026, 3, 2), category="Sales", description="Tickets")]


def uncomment(text):
    return "\n".join(line.removeprefix("# ") if line[2:3].isdigit() else line for line in text.splitlines())


def test_untouched_text_edits_nothing():
    assert parse_bulk_edit(to_bulk_edit_text(sample()), sample()) == ([], [])


def test_round_trip():
    original = sample()
    edited, errors = parse_bulk_edit(uncomment(to_bulk_edit_text(original)), original)
    assert errors == []
    assert [vars(t) for t in edited] == [vars(t) for t in original]  # incl. "|" in description


def test_edit_one_line():
    original = sample()
    text = "\n\n  # 1 | 01/03/2026 | 1 | 0 | Equipment | - | ignored\n2 | 3/3/2026 | $7.005 |  | Arc Grants | - | Grant\n"
    edited, errors = parse_bulk_edit(text, original)
    assert errors == [] and len(edited) == 1
    t = edited[0]
    assert (t.id, t.type, t.date, t.amount, t.gst_amount, t.category, t.person) == (
        original[1].id, "CR", date(2026, 3, 3), Decimal("7.01"), Decimal("0.00"), "Arc Grants", None)


def test_malformed_lines():
    original = sample()
    future = (sydney_today() + timedelta(days=2)).strftime("%d/%m/%Y")
    lines = [
        "1 | 01/03/2026 | 1",                                    # too few parts
        "x | 01/03/2026 | 1 | 0 | Equipment | - | d",            # not a number
        "3 | 01/03/2026 | 1 | 0 | Equipment | - | d",            # out of range
        "0 | 01/03/2026 | 1 | 0 | Equipment | - | d",
        "1 | 01/03/2026 | 1 | 0 | Sales | - | d",                # income category on an expense
        "2 | 01/03/2026 | 1 | 0 | Sales | - | ",                 # empty description
        "2 | 01/03/2026 | 1 | 0 | Sales | " + "p" * 51 + " | d",
        "2 | 01/03/2026 | lots | 0 | Sales | - | d",
        "2 | " + future + " | 1 | 0 | Sales | - | d",
        "1 | 01/03/2026 | 1 | 0 | Equipment | - | ok",
        "1 | 02/03/2026 | 2 | 0 | Equipment | - | again",        # duplicate
    ]
    edited, errors = parse_bulk_edit("\n".join(lines), original)
    assert len(edited) == 1 and edited[0].description == "ok"
    assert [e.split(":")[0] for e in errors] == [f"line {n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11)]
    assert "category has to be one of" in errors[4] and "1-200" in errors[5] and "50 chars max" in errors[6]
    assert "have to be numbers" in errors[7] and "future" in errors[8] and "more than once" in errors[9]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
