"""/pet fight on a real database (lives here for the fake discord harness)."""
import time

import pytest

from cogs.economy.pets import Pets
from database import Pet, database
from tests.society.harness import FakeInteraction, invoke
from views.portal import ConfirmView


async def give_pet(user_id: int, name: str, wallet: int):
    user = await database.users.get_by_id(user_id)
    user.wallet, user.pet = wallet, Pet(type="cat", name=name, fed_at=int(time.time()))
    await database.users.update_by_id(user.id, user)


@pytest.fixture
def opponent_accepts(monkeypatch):
    # the harness presses buttons as the caller, the challenge is the opponent's to accept
    async def anyone(self, interaction):
        return True
    monkeypatch.setattr(ConfirmView, "interaction_check", anyone)


async def test_winner_takes_both_bets_and_records_the_fight(soc, opponent_accepts):
    await give_pet(soc.exec.id, "Tom", 500)
    await give_pet(soc.member.id, "Kit", 300)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Pets(soc.bot).fight_, itx, opponent=soc.member, bet=200)

    me, them = await database.users.get_by_id(soc.exec.id), await database.users.get_by_id(soc.member.id)
    assert me.wallet + them.wallet == 800  # coins only move between the two
    assert (me.wallet, them.wallet) in ((700, 100), (300, 500))  # 500 and 300 in, 200 each at stake
    assert me.pet and them.pet and (me.pet.wins, me.pet.losses) in ((1, 0), (0, 1))
    assert me.pet.wins == them.pet.losses and "wins" in itx.text()

    # a second challenge straight away is on cooldown
    again = FakeInteraction(soc.bot, soc.exec)
    await invoke(Pets(soc.bot).fight_, again, opponent=soc.member, bet=0)
    assert "resting" in again.text()


async def test_declined_or_unaffordable_fights_move_nothing(soc):
    await give_pet(soc.exec.id, "Tom", 500)
    await give_pet(soc.member.id, "Kit", 50)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Pets(soc.bot).fight_, itx, opponent=soc.member, bet=100)  # caller can't accept their own challenge
    assert "didn't accept" in itx.text()
    assert (await database.users.get_by_id(soc.exec.id)).wallet == 500


async def test_opponent_who_cant_cover_gets_refunded(soc, opponent_accepts):
    await give_pet(soc.exec.id, "Tom", 500)
    await give_pet(soc.member.id, "Kit", 50)
    itx = FakeInteraction(soc.bot, soc.exec)
    await invoke(Pets(soc.bot).fight_, itx, opponent=soc.member, bet=100)
    assert "can't cover" in itx.text()
    assert (await database.users.get_by_id(soc.exec.id)).wallet == 500
    assert (await database.users.get_by_id(soc.member.id)).wallet == 50
