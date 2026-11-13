import asyncio
from types import SimpleNamespace

import cogs.games.poker as poker
from database import database
from database.users import User, UserDatabase


def test_poker_refunds_last_run_on_load():
    saved = [{"_id": 1, "stacks": {"7": 500}}]
    paid = []

    async def take_all():
        docs, saved[:] = list(saved), []
        return docs

    async def credit(user_id, coins):
        paid.append((user_id, coins))

    real_take, real_credit = database.poker.take_all, poker.credit
    database.poker.take_all, poker.credit = take_all, credit
    try:
        cog = poker.PokerCog(SimpleNamespace())  # type: ignore[arg-type]
        asyncio.run(cog.cog_load())
    finally:
        database.poker.take_all, poker.credit = real_take, real_credit
    assert paid == [(7, 500)]


class CooldownCol:
    # find_one_and_update w/ the {path <= now or missing} filter claim_cooldown sends
    def __init__(self):
        self.cooldowns: dict[str, int] = {}

    async def find_one_and_update(self, query, update, projection=None):
        (path, _), = update["$set"].items()
        key = path.split(".", 1)[1]
        now = query["$or"][0][path]["$lte"]
        if key in self.cooldowns and self.cooldowns[key] > now:
            return None
        before = {"cooldowns": dict(self.cooldowns)}
        self.cooldowns[key] = update["$set"][path]
        return before


def test_cooldown_can_only_be_claimed_once():
    users = UserDatabase(None, CooldownCol(), User)  # type: ignore[arg-type]
    first = asyncio.run(users.claim_cooldown(1, "daily", 86400, now=1000))
    double_click = asyncio.run(users.claim_cooldown(1, "daily", 86400, now=1001))
    tomorrow = asyncio.run(users.claim_cooldown(1, "daily", 86400, now=1000 + 86400))
    assert first == 0  # never used before
    assert double_click is None
    assert tomorrow == 1000 + 86400  # previous ready time, for the streak


def test_abandoned_poker_table_closes_and_refunds():
    paid = []

    async def credit(user_id, coins):
        paid.append((user_id, coins))

    async def noop(*_):
        await asyncio.sleep(0)  # yield like the real db, so a self cancel would show up

    cog = poker.PokerCog(SimpleNamespace())  # type: ignore[arg-type]
    table = poker.Table(1, 7, 1000, 10)
    table.game.seats = [poker.Seat(7, "a", 1000), poker.Seat(8, "b", 1000)]
    table.view = SimpleNamespace(refresh=lambda: None, stop=lambda: None)  # type: ignore[assignment]
    cog.tables[1] = table

    async def run():
        async with table.lock:
            await cog.deal(table)
        while not table.closed:
            await asyncio.sleep(0)

    real = (database.poker.save, database.poker.delete, poker.credit, poker.TURN_SECONDS, poker.NEXT_HAND_SECONDS)
    database.poker.save, database.poker.delete, poker.credit = noop, noop, credit
    poker.TURN_SECONDS = poker.NEXT_HAND_SECONDS = 0
    try:
        asyncio.run(asyncio.wait_for(run(), 5))
    finally:
        database.poker.save, database.poker.delete, poker.credit, poker.TURN_SECONDS, poker.NEXT_HAND_SECONDS = real
    assert 1 not in cog.tables and sum(c for _, c in paid) == 2000


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
