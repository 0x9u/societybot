import asyncio
from datetime import date
from types import SimpleNamespace

from database import SocietyConfig
from database.users import User, UserDatabase
from cogs.society.transactions import select_transaction_ids


def test_fy_label():
    society = SocietyConfig(_id=1, financial_year_end=(10, 15))
    assert society.fy_label(date(2026, 10, 15)) == 2026
    assert society.fy_label(date(2026, 10, 16)) == 2027
    assert SocietyConfig(_id=1).fy_label(date(2026, 12, 31)) == 2026


def test_select_transaction_ids():
    society = SocietyConfig(_id=1, ledger_transactions=["l"], event_transactions={"9": ["e"]},
                            portfolio_transactions={"events": ["p"]},
                            archive_transactions={"2025": ["a"]},
                            archive_portfolio_transactions={"2025": {"events": ["ap"]}})
    assert select_transaction_ids(society, None, None, None) == ["l"]
    assert select_transaction_ids(society, "9", "events", 2025) == ["e"]  # event wins
    assert select_transaction_ids(society, None, "events", None) == ["p"]
    assert select_transaction_ids(society, None, "events", 2025) == ["ap"]
    assert select_transaction_ids(society, None, None, 2025) == ["a"]
    assert isinstance(select_transaction_ids(society, "missing", None, None), str)


class FakeCollection:
    def __init__(self, wallet: int):
        self.doc = {"wallet": wallet, "inventory": {"milk": 1}}
        self.calls: list[tuple[dict, dict]] = []

    async def update_one(self, query, stages):
        self.calls.append((query, stages))
        # apply the guards like mongo would
        for key, cond in query.items():
            if key == "_id":
                continue
            field, _, sub = key.partition(".")
            value = self.doc[field].get(sub) if sub else self.doc[field]
            if (isinstance(cond, dict) and (value or 0) < cond["$gte"]) or (not isinstance(cond, dict) and value != cond):
                return SimpleNamespace(matched_count=0)
        for key, delta in stages.get("$inc", {}).items():
            field, _, sub = key.partition(".")
            if sub:
                self.doc[field][sub] = self.doc[field].get(sub, 0) + delta
            else:
                self.doc[field] += delta
        for key in stages.get("$unset", {}):
            field, _, sub = key.partition(".")
            self.doc[field].pop(sub, None)
        return SimpleNamespace(matched_count=1)


def test_user_update_is_delta_and_guarded():
    col = FakeCollection(wallet=100)
    users = UserDatabase(None, col, User)  # type: ignore[arg-type]

    def loaded() -> User:
        user = User(_id=1, wallet=col.doc["wallet"], inventory=dict(col.doc["inventory"]))
        user._snapshot = user.model_dump(by_alias=True)
        return user

    # two transfers loaded the same 100 coins, only one may spend them
    first, second = loaded(), loaded()
    first.wallet -= 100
    second.wallet -= 100
    assert asyncio.run(users.update_by_id(1, first))
    assert not asyncio.run(users.update_by_id(1, second))
    assert col.doc["wallet"] == 0

    # a credit lands on top of a concurrent change instead of overwriting it
    stale = loaded()
    col.doc["wallet"] += 50
    stale.wallet += 10
    assert asyncio.run(users.update_by_id(1, stale))
    assert col.doc["wallet"] == 60
    assert col.calls[-1][1] == {"$inc": {"wallet": 10}}

    # using up the last item removes it, but only once
    a, b = loaded(), loaded()
    del a.inventory["milk"]
    del b.inventory["milk"]
    assert asyncio.run(users.update_by_id(1, a))
    assert not asyncio.run(users.update_by_id(1, b))
    assert "milk" not in col.doc["inventory"]

    # the house may go negative when told to
    house = loaded()
    house.wallet -= 1000
    assert asyncio.run(users.update_by_id(1, house, guard=False))
    assert col.doc["wallet"] == -940


def test_build_transaction():
    from datetime import timedelta
    from decimal import Decimal
    from database import Transaction
    from database.society import sydney_today
    from modals.society.transaction_form import build_transaction
    base = Transaction(type="DR", amount="1", date=date(2026, 1, 1), receipt_id="r", event_id="9", settled=True)
    build = lambda d="1/2/2026", cost="1", gst="": build_transaction(base, d, cost, gst, "d", "Equipment", "Ash")

    t = build(cost=" $89.5 ", gst="$8.14")
    assert (t.id, t.date, t.amount, t.gst_amount, t.receipt_id, t.event_id, t.settled, t.person) == (
        base.id, date(2026, 2, 1), Decimal("89.50"), Decimal("8.14"), "r", "9", True, "Ash")  # day first
    assert build(gst="  ").gst_amount == 0
    assert build(d=sydney_today().strftime("%d/%m/%Y")).date == sydney_today()
    assert build(d=(sydney_today() + timedelta(days=1)).strftime("%d/%m/%Y")) == "Date cannot be in the future."
    for bad in ("31/02/2026", "garbage", ""):
        assert build(d=bad).startswith("Couldn't parse date")
    for cost, gst in (("abc", ""), ("1", "ten"), ("", ""), ("inf", ""), ("NaN", ""), ("1", "-Infinity")):
        assert build(cost=cost, gst=gst) == "Cost and GST must be numbers, e.g. `89.50`"

    # edits keep what Arc's activity grant needs
    base = base.model_copy(update={"alcohol_amount": Decimal("20"), "foreign_amount": "USD 20.00"})
    t = build(cost="30")
    assert (t.alcohol_amount, t.foreign_amount) == (Decimal("20.00"), "USD 20.00")
    assert build(cost="10") == "The alcohol part ($20.00) can't be more than the cost."


def test_paid_tickets_total():
    from decimal import Decimal
    from utils.society.rubric import RubricTicket, RubricAPIError, paid_tickets_total
    ticket = lambda bill, paid=True: RubricTicket(ticket_id=1, ticket_type_name="GA", total_bill=bill, paid=paid)
    assert paid_tickets_total([]) == (Decimal("0"), 0)
    assert paid_tickets_total([ticket("$1,234.50"), ticket(" 10 "), ticket(""), ticket("$99", paid=False)]) == (
        Decimal("1244.50"), 3)  # free ticket counts, unpaid doesn't
    try:
        paid_tickets_total([ticket("Free")])
        assert False
    except RubricAPIError:
        pass
    assert paid_tickets_total([ticket("Free", paid=False)]) == (Decimal("0"), 0)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
