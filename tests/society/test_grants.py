from datetime import date
from decimal import Decimal

from config import ArcConfig
from database import SocietyConfig, Transaction, Claim
from utils.society.grants import summarise, claim_warning
from utils.society.portal import tier_for_members

ARC = ArcConfig()
SOCIETY = SocietyConfig(_id=1, financial_year=2026)


def spend(amount, category="Equipment", kind="DR", day=date(2026, 3, 1)):
    return Transaction(type=kind, amount=amount, date=day, category=category, receipt_id="r" if kind == "DR" else None)

def claim(amount):
    return Claim(guild_id=1, submitter_id=2, amount=amount, supplier="s", description="d",
                 expense_date=date(2026, 4, 1), category="Equipment", receipt_id="r")


def test_tiers_follow_arc_member_counts():
    # arc.unsw.edu.au: 5-74 bronze $1500, 75-249 silver $2500, 250+ gold $4000
    assert [(tier_for_members(n).name, tier_for_members(n).annual_grant_limit) for n in (10, 75, 249, 250)] == [
        ("Bronze", 1500), ("Silver", 2500), ("Silver", 2500), ("Gold", 4000)]


def test_counts_every_transaction_and_pending_claim():
    transactions = [spend(1000), spend(400, kind="CR", category="Arc Grants"), spend(200, kind="CR", category="Sales"),
                    spend(999, day=date(2025, 6, 1))]  # last year, ignored
    summary = summarise(transactions, [claim(600)], 2026, SOCIETY.fy_label, tier_for_members(10), 10, ARC)
    assert summary.received == 400 and summary.expenses == 1000 and summary.pending_claims == 600
    assert summary.projected == Decimal("800.00")  # half of 1000 + 600
    assert summary.remaining == 1100 and summary.level == "ok"


def test_warnings():
    bronze = tier_for_members(10)
    fine = summarise([spend(1000)], [], 2026, SOCIETY.fy_label, bronze, 10, ARC)
    assert claim_warning(fine, Decimal("0")) is None
    close = summarise([spend(2700)], [], 2026, SOCIETY.fy_label, bronze, 10, ARC)  # projects $1350 of $1500
    assert close.level == "warn" and "90%" in claim_warning(close, Decimal("0"))
    over = summarise([spend(4000)], [], 2026, SOCIETY.fy_label, bronze, 10, ARC)
    assert over.level == "over" and over.uncovered == 500 and "won't be covered" in claim_warning(over, Decimal("0"))
    used_up = summarise([spend(1500, kind="CR", category="Arc Grants")], [], 2026, SOCIETY.fy_label, bronze, 10, ARC)
    assert "used up" in claim_warning(used_up, Decimal("10"))


def test_limits_come_from_config():
    custom = ArcConfig(tiers=[{"name": "Only", "min_members": 0, "annual_grant_limit": 100, "printing_allowance": 0}],
                       grant_expense_share=1.0)
    summary = summarise([spend(150)], [], 2026, SOCIETY.fy_label, custom.tiers[0], 3, custom)
    assert summary.limit == 100 and summary.projected == 150 and summary.level == "over"


def test_grant_summary():
    import asyncio
    import time
    import utils.society.portal as portal
    from database import database

    class Fake:
        async def get_by_id(self, guild_id):
            return SocietyConfig(_id=guild_id, financial_year=2026, transactions={"t": spend(1000)})
        async def list(self, guild_id, statuses):
            assert statuses == ["REIMBURSEMENT_PENDING"]
            return [claim(600)]
    class NoRubric:
        async def get_by_id(self, guild_id):
            return None

    real = {n: getattr(database, n, None) for n in ("society", "claims", "rubrics")}
    database.society = database.claims = Fake()
    database.rubrics = NoRubric()
    try:
        portal._member_count_cache.pop(43, None)
        assert "/rubric setup" in asyncio.run(portal.grant_summary(43))  # no member count, no budget
        portal._member_count_cache[43] = (time.time(), 10)
        summary = asyncio.run(portal.grant_summary(43, 2026))
    finally:
        for n, v in real.items():
            setattr(database, n, v)
        portal._member_count_cache.pop(43, None)
    assert summary.limit == tier_for_members(10).annual_grant_limit
    assert summary.expenses == 1000 and summary.pending_claims == 600


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
