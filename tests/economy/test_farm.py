import asyncio
import random
from types import SimpleNamespace

from database.users import User, UserDatabase
from utils.economy.farm import CROPS, START_PLOTS, MAX_PLOTS, plant, water, harvest, plot_cost, golden_id, GOLDEN_CHANCE
from utils.economy.items import get_item_by_id
from utils.economy.farm import progress_bar


def test_every_crop_is_an_item_and_profitable():
    for crop_id, crop in CROPS.items():
        assert get_item_by_id(crop_id).sell == crop.sell
        assert get_item_by_id(golden_id(crop_id)).rarity == "epic"
        assert crop.sell > crop.seed_cost  # growing it is worth it
    # slower crops pay more per hour so they're worth waiting for
    per_hour = [(c.sell - c.seed_cost) / c.grow_seconds for c in CROPS.values()]
    assert per_hour == sorted(per_hour)


def test_plant_fills_empty_plots_only():
    farm: dict = {}
    assert [plant(farm, START_PLOTS, "wheat", 0) for _ in range(4)] == [0, 1, 2, None]
    assert farm["0"]["ready_at"] == CROPS["wheat"].grow_seconds


def test_water_once_speeds_up():
    farm: dict = {}
    plant(farm, 3, "pumpkin", 0)  # 3600s
    assert water(farm, 600) == 1 and farm["0"]["ready_at"] == 600 + int(3000 * 0.75)
    assert water(farm, 700) == 0  # only once


def test_harvest_takes_ready_crops():
    farm: dict = {}
    plant(farm, 3, "wheat", 0)
    plant(farm, 3, "dragonfruit", 0)
    items, expected = harvest(farm, CROPS["wheat"].grow_seconds, random.Random(1))
    assert items in (["wheat"], [golden_id("wheat")]) and list(expected) == ["0"]
    assert list(farm) == ["1"]  # the dragonfruit keeps growing
    golden = sum(harvest({"0": {"crop": "wheat", "ready_at": 0, "watered": False}}, 1, random.Random(i))[0][0]
                 .startswith("golden") for i in range(5000))
    assert abs(golden / 5000 - GOLDEN_CHANCE) < 0.01


def test_plot_prices_double():
    assert [plot_cost(n) for n in range(START_PLOTS, MAX_PLOTS)] == [500, 1000, 2000, 4000, 8000, 16000]


def test_harvest_twice_is_blocked():
    # the same plot can only be emptied once, even if two harvests run at the same time
    col = FakeCol({"0": {"crop": "wheat", "ready_at": 5, "watered": False}})
    users = UserDatabase(None, col, User)  # type: ignore[arg-type]
    first, second = loaded(col), loaded(col)
    results = []
    for user in (first, second):
        items, expected = harvest(user.farm, 10, random.Random(3))
        user.inventory[items[0]] = 1
        results.append(asyncio.run(users.update_by_id(1, user, expect={f"farm.{i}.ready_at": r for i, r in expected.items()})))
    assert results == [True, False] and sum(col.doc["inventory"].values()) == 1


def test_harvest_and_plant_at_once_dont_undo_each_other():
    # both load the farm before either saves; the plant mustn't write the harvested crop back
    col = FakeCol({"0": {"crop": "wheat", "ready_at": 5, "watered": False}})
    users = UserDatabase(None, col, User)  # type: ignore[arg-type]
    harvester, planter = loaded(col), loaded(col)
    items, expected = harvest(harvester.farm, 10, random.Random(3))
    harvester.inventory[items[0]] = 1
    plant(planter.farm, 3, "carrot", 10)
    assert asyncio.run(users.update_by_id(1, harvester, expect={f"farm.{i}.ready_at": r for i, r in expected.items()}))
    assert asyncio.run(users.update_by_id(1, planter))
    assert list(col.doc["farm"]) == ["1"] and col.doc["farm"]["1"]["crop"] == "carrot"


class FakeCol:
    # applies the per-plot $set/$unset, the inventory $inc and plot equality checks like mongo
    def __init__(self, farm: dict):
        self.doc = {"farm": farm, "inventory": {}}

    async def update_one(self, query, stages):
        for key, want in query.items():
            if key.startswith("farm."):
                _, plot, *field = key.split(".")
                stored = self.doc["farm"].get(plot)
                have = (stored or {}).get(field[0]) if field else stored
                if (have is not None) != want["$exists"] if isinstance(want, dict) and "$exists" in want else have != want:
                    return SimpleNamespace(matched_count=0)
        for key, value in stages.get("$set", {}).items():
            if key.startswith("farm."):
                self.doc["farm"][key.split(".")[1]] = value
        for key in stages.get("$unset", {}):
            if key.startswith("farm."):
                self.doc["farm"].pop(key.split(".")[1], None)
        for key, delta in stages.get("$inc", {}).items():
            sub = key.split(".")[1]
            self.doc["inventory"][sub] = self.doc["inventory"].get(sub, 0) + delta
        return SimpleNamespace(matched_count=1)


def loaded(col: FakeCol) -> User:
    user = User(_id=1, farm={k: dict(v) for k, v in col.doc["farm"].items()})
    user._snapshot = user.model_dump(by_alias=True)
    return user


def test_progress_bar():
    crop = next(iter(CROPS))
    grow = CROPS[crop].grow_seconds
    assert progress_bar({"crop": crop, "ready_at": 1000 + grow}, 1000) == ":white_large_square:" * 10
    assert progress_bar({"crop": crop, "ready_at": 1000 + grow // 2}, 1000, width=4) == ":green_square::green_square::white_large_square::white_large_square:"
    assert progress_bar({"crop": crop, "ready_at": 1000}, 1000) == ":green_square:" * 10
    assert progress_bar({"crop": crop, "ready_at": 0}, 10 ** 9) == ":green_square:" * 10  # overdue caps at full


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_watering_a_plot_harvested_meanwhile_doesnt_bring_it_back():
    col = FakeCol({"0": {"crop": "wheat", "ready_at": 50, "watered": False}})
    users = UserDatabase(None, col, User)  # type: ignore[arg-type]
    waterer, harvester = loaded(col), loaded(col)
    assert water(waterer.farm, 10)
    items, expected = harvest(harvester.farm, 60, random.Random(3))
    harvester.inventory[items[0]] = 1
    assert asyncio.run(users.update_by_id(1, harvester, expect={f"farm.{i}.ready_at": r for i, r in expected.items()}))
    assert not asyncio.run(users.update_by_id(1, waterer))
    assert col.doc["farm"] == {}
