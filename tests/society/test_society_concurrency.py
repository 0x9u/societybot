import asyncio
from datetime import date

from database.society import SocietyConfig, Transaction, sydney_today


async def test_simultaneous_adds_all_land(db):
    await db.society._col.insert_one(SocietyConfig(_id=1).model_dump(by_alias=True))
    transactions = [Transaction(type="CR", amount="1") for _ in range(10)]

    results = await asyncio.gather(*(db.society.add_transaction(1, t) for t in transactions))

    assert results == [None] * 10
    society = await db.society.get_by_id(1)
    assert set(society.ledger_transactions) == {t.id for t in transactions}


async def test_rollover_from_a_stale_read_keeps_what_was_just_added(db, monkeypatch):
    year = sydney_today().year
    old = Transaction(_id="old", type="CR", amount="1", date=date(year - 1, 6, 1))
    await db.society._col.insert_one(SocietyConfig(_id=2, financial_year=year - 1, ledger_transactions=["old"],
                                                   transactions={"old": old}).model_dump(by_alias=True))
    stale = await db.society.get_by_id(2)
    await db.society.add_transaction(2, Transaction(_id="first", type="CR", amount="2"))

    real, reads = db.society.get_by_id, iter([stale])

    async def stale_once(oid):
        return next(reads, None) or await real(oid)
    monkeypatch.setattr(db.society, "get_by_id", stale_once)
    await db.society.add_transaction(2, Transaction(_id="second", type="CR", amount="3"))

    society = await real(2)
    assert society.ledger_transactions == ["first", "second"]
    assert society.archive_transactions == {str(year - 1): ["old"]}
