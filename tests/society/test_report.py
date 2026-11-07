import io
import os
import random
from datetime import date

import pandas as pd

from database import SocietyConfig, Transaction, Claim
from cogs.society.transactions import build_report, budget_rows
from utils.society.report import monthly, by_category, claim_totals


def sample(seed: int = 0):
    rng = random.Random(seed)
    society = SocietyConfig(_id=1, financial_year=2026,
                            budgets={"2026": {"Food/Non-Alcoholic Drinks": "1500", "Equipment": "800",
                                              "Booking/Venue Hire": "600"}})
    transactions = []
    for month in range(1, 11):
        transactions.append(Transaction(type="CR", amount=rng.randint(300, 1500), date=date(2026, month, 5),
                                        category=rng.choice(["Sales", "Membership fees", "Sponsorship", "Arc Grants"])))
        for _ in range(2):
            transactions.append(Transaction(type="DR", amount=rng.randint(40, 400), date=date(2026, month, 12),
                                            receipt_id="r", category=rng.choice(
                                                ["Food/Non-Alcoholic Drinks", "Equipment", "Booking/Venue Hire", "Merchandise"])))
    claims = [Claim(guild_id=1, submitter_id=2, amount=a, supplier="s", description="d", expense_date=date(2026, 3, 1),
                    category="Equipment", receipt_id="r", status=s)
              for a, s in [(45, "REIMBURSED"), (120, "REIMBURSED"), (60, "REIMBURSEMENT_PENDING"), (300, "REJECTED")]]
    return society, transactions, claims


def test_report_numbers_add_up():
    society, transactions, claims = sample()
    months = monthly(transactions)
    assert [m for m, _, _ in months][:2] == ["Jan 2026", "Feb 2026"]
    assert round(sum(i for _, i, _ in months), 2) == round(sum(float(t.amount) for t in transactions if t.type == "CR"), 2)
    assert by_category(transactions, "DR") == sorted(by_category(transactions, "DR"), key=lambda r: -r[1])
    assert claim_totals(claims) == [("REIMBURSED", 2, 165.0), ("REIMBURSEMENT_PENDING", 1, 60.0), ("REJECTED", 1, 300.0)]


def test_report_files(out_dir: str | None = None):
    society, transactions, claims = sample()
    budget = budget_rows(society, 2026, transactions, [c for c in claims if c.status == "REIMBURSEMENT_PENDING"])
    files, embed = build_report("Femboy Society", 2026, transactions, claims, budget)
    names = [f.filename for f in files]
    assert names == ["1-monthly.png", "2-income.png", "3-expenses.png", "4-budget.png", "5-claims.png",
                     "treasurer-report-FY2026.xlsx"]
    assert embed.image.url == "attachment://1-monthly.png"
    sheet = pd.read_excel(io.BytesIO(files[-1].fp.read()), sheet_name=None)
    assert set(sheet) == {"Monthly", "Income", "Expenses", "Budget", "Claims"}
    for f in files:
        f.fp.seek(0)
        assert f.fp.read(4) in (b"\x89PNG", b"PK\x03\x04")  # real png / xlsx
        if out_dir:
            f.fp.seek(0)
            open(os.path.join(out_dir, f.filename), "wb").write(f.fp.read())


if __name__ == "__main__":
    import sys
    test_report_numbers_add_up()
    print("ok test_report_numbers_add_up")
    test_report_files(sys.argv[1] if len(sys.argv) > 1 else None)
    print("ok test_report_files")
