import asyncio
from types import SimpleNamespace

import cogs.games.poker as poker
from database import database
from database.users import User, UserDatabase


def test_poker_refund_runs_once_per_process():
    # on_ready fires again after a dropped connection; live tables must not be refunded then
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
        asyncio.run(cog.on_ready())
        # a table started after the restart, then the connection drops and comes back
        saved.append({"_id": 2, "stacks": {"8": 900}})
        asyncio.run(cog.on_ready())
    finally:
        database.poker.take_all, poker.credit = real_take, real_credit
    assert paid == [(7, 500)]


class CooldownCol:
    # find_one_and_update with the {path <= now or missing} filter claim_cooldown sends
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
