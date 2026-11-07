import asyncio
from datetime import date
from decimal import Decimal

from config import ArcConfig
from database import BankAccount, Transaction
from utils.society.grants import summarise
from utils.society.portal import tier_for_members
import cogs.society.claims as claims


def test_bank_line():
    bank = BankAccount(_id=1, account_name="Ash", bsb="123-456", account_number="12345678")
    assert claims.bank_line(bank) == "Ash / BSB 123-456 · Acct 12345678"
    bank.pay_id = "ash@example.com"
    assert claims.bank_line(bank).endswith(" / PayID ash@example.com")


def test_grant_warning():
    bronze = tier_for_members(10)
    over = summarise([Transaction(type="DR", amount=bronze.annual_grant_limit * 4, date=date(2026, 3, 1),
                                  category="Equipment", receipt_id="r")],
                     [], 2026, lambda d: d.year, bronze, 10, ArcConfig())

    async def no_rubric(guild_id):
        return "run `/rubric setup` first"
    async def over_budget(guild_id):
        return over

    real = claims.grant_summary
    try:
        claims.grant_summary = no_rubric
        assert asyncio.run(claims.grant_warning(1)) is None  # no rubric means no warning
        claims.grant_summary = over_budget
        assert "won't be covered" in asyncio.run(claims.grant_warning(1))
    finally:
        claims.grant_summary = real


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
