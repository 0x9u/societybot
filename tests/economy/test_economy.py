import random
from itertools import product

from config import config
from utils.economy.economy import (DAY, LOOT_TABLES, SLOT_SYMBOLS, TWO_OF_A_KIND, RECIPES, daily_reward, next_streak, roll_loot,
                           slots_payout, spin, work_pay, earn_multiplier, prestige_cost, missing_ingredients,
                           heist_chance, heist_split, draw_winner)
from utils.economy.items import get_item_by_id, ITEMS, RARITY_EMOJI
from utils.economy.economy import PET_FULL_FOR, pet_is_fed


def test_slots_keep_a_house_edge():
    total = sum(w for _, w, _ in SLOT_SYMBOLS)
    p = {s: w / total for s, w, _ in SLOT_SYMBOLS}
    expected = sum(p[a] * p[b] * p[c] * slots_payout([a, b, c], 1000) / 1000 for a, b, c in product(p, repeat=3))
    assert 0.95 < expected < 1, expected


def test_slots_payouts():
    # symbols come from the local config.yml
    (a, _, a_mult), (b, _, _), (c, _, _) = SLOT_SYMBOLS[:3]
    assert slots_payout([a, a, a], 10) == 10 * a_mult
    assert slots_payout([a, a, b], 10) == int(10 * TWO_OF_A_KIND)
    assert slots_payout([a, b, c], 10) == 0
    assert len(spin(random.Random(1))) == 3


def test_daily_streak():
    now = 10 * DAY
    assert next_streak(0, 0, now) == 1  # first claim
    assert next_streak(4, now - DAY // 2, now) == 5  # claimed within a day of it being ready
    assert next_streak(4, now - 2 * DAY, now) == 1  # missed a day
    assert daily_reward(1) == config.economy.daily_reward
    assert daily_reward(1000) == daily_reward(31)  # bonus is capped


def test_loot_tables():
    for activity, table in LOOT_TABLES.items():
        for loot in table:
            assert loot.item_id is None or get_item_by_id(loot.item_id) is not None, loot.item_id
            assert not get_item_by_id(loot.item_id).buyable if loot.item_id else True
        rng = random.Random(0)
        for _ in range(200):
            loot, coins = roll_loot(activity, rng)
            assert loot.coins[0] <= coins <= loot.coins[1]



def test_jobs_and_multipliers():
    assert 20 <= work_pay(None, 0, random.Random(0)) <= 60
    assert 500 + 75 <= work_pay("president", 15, random.Random(0)) <= 800 + 75
    assert earn_multiplier(0, None, 0, 0) == 1
    assert round(earn_multiplier(2, "cat", 100, 100 + 60), 4) == round(1.2 * 1.1, 4)  # fed cat
    assert earn_multiplier(0, "cat", 0, DAY + 1) == 1  # hungry, no bonus
    assert prestige_cost(0) < prestige_cost(1)


def test_crafting():
    inventory = {"bottle_cap": 6, "old_boot": 1}
    assert missing_ingredients(inventory, "lucky_charm", 1) == {}
    assert missing_ingredients(inventory, "lucky_charm", 2) == {"bottle_cap": 4, "old_boot": 1}
    for output, ingredients in RECIPES.items():
        assert get_item_by_id(output) is not None
        assert all(get_item_by_id(i) is not None for i in ingredients)


def test_heist_and_lottery():
    assert heist_chance(1) < heist_chance(3) <= heist_chance(100) == 0.8
    stolen, share = heist_split(10_000, 3, random.Random(0))
    assert stolen == share * 3 and 1000 <= stolen <= 3000
    assert draw_winner({}) is None
    rng = random.Random(0)
    wins = sum(draw_winner({"1": 9, "2": 1}, rng) == 1 for _ in range(1000))
    assert 850 < wins < 950


def test_rarity():
    assert all(item.rarity in RARITY_EMOJI for item in ITEMS)
    # a lucky charm makes rare finds more likely, never less
    hits = lambda lucky: sum(roll_loot("fish", random.Random(i), lucky)[0].weight <= 3 for i in range(3000))
    assert hits(True) > hits(False)
    for table in LOOT_TABLES.values():
        mythic = [l for l in table if l.item_id and get_item_by_id(l.item_id).rarity == "mythic"]  # type: ignore[union-attr]
        assert mythic and sum(l.weight for l in mythic) / sum(l.weight for l in table) < 0.002


def test_tycoons():
    from utils.economy.items import TYCOONS
    # saved on users by position, the originals must never move
    assert [t.name for t in TYCOONS[:4]] == ["Femboy", "Milk Farms", "Cookie Factories", "Femboy Maid Cafes"]
    assert len({t.name.lower() for t in TYCOONS}) == len(TYCOONS)
    assert all(get_item_by_id(f"tycoon_items_{i}") is not None for i in range(len(TYCOONS)))
    # each newer tier earns more per hour and needs a higher level
    per_hour = [t.coins * 3600 / t.rate for t in TYCOONS]
    assert per_hour == sorted(per_hour)
    # pays back in 2+ hours, faster lets a new user compound into overflow
    assert all(t.coins * 3600 / t.rate / t.item_cost <= 0.5 for t in TYCOONS), [t.name for t in TYCOONS]
    assert [t.item_level_requirement for t in TYCOONS] == sorted(t.item_level_requirement for t in TYCOONS)


def test_pet_is_fed_boundary():
    assert pet_is_fed(100, 100)
    assert pet_is_fed(100, 100 + PET_FULL_FOR - 1)
    assert not pet_is_fed(100, 100 + PET_FULL_FOR)
    assert not pet_is_fed(0, 10 ** 10)  # never fed


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
