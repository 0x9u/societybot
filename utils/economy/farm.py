import random
from dataclasses import dataclass

from config import config

MINUTE = 60
_farm = config.farm
START_PLOTS, MAX_PLOTS = _farm.start_plots, _farm.max_plots
WATER_SPEEDUP = _farm.water_speedup  # watering cuts the time left by this much
GOLDEN_CHANCE = _farm.golden_chance
GOLDEN_MULTIPLIER = _farm.golden_multiplier


@dataclass(frozen=True)
class Crop:
    name: str
    emoji: str
    seed_cost: int
    grow_seconds: int
    sell: int
    level: int

# NOTE: crop ids are also inventory item ids, rename one and players' harvests of it disappear
CROPS: dict[str, Crop] = {cid: Crop(cid, c.emoji, c.seed_cost, int(c.grow_minutes * MINUTE), c.sell, c.level)
                          for cid, c in _farm.crops.items()}

def plot_cost(plots: int) -> int:
    return _farm.plot_base_cost * 2 ** (plots - START_PLOTS)

def golden_id(crop_id: str) -> str:
    return f"golden_{crop_id}"


def plant(farm: dict[str, dict], plots: int, crop_id: str, now: int) -> int | None:
    for i in range(plots):
        if str(i) not in farm:
            farm[str(i)] = {"crop": crop_id, "ready_at": now + CROPS[crop_id].grow_seconds, "watered": False}
            return i
    return None

def water(farm: dict[str, dict], now: int) -> int:
    watered = 0
    for plot in farm.values():
        if not plot["watered"] and plot["ready_at"] > now:
            plot["ready_at"] = now + int((plot["ready_at"] - now) * (1 - WATER_SPEEDUP))
            plot["watered"] = True
            watered += 1
    return watered

def harvest(farm: dict[str, dict], now: int, rng=random) -> tuple[list[str], dict[str, int]]:
    # empties ready plots, returns (item ids got, {plot: ready_at} so the write can check nobody beat us to it)
    items, expected = [], {}
    for index, plot in list(farm.items()):
        if plot["ready_at"] <= now:
            expected[index] = plot["ready_at"]
            items.append(golden_id(plot["crop"]) if rng.random() < GOLDEN_CHANCE else plot["crop"])
            del farm[index]
    return items, expected

def progress_bar(plot: dict, now: int, width: int = 10) -> str:
    total = CROPS[plot["crop"]].grow_seconds
    done = 1 - max(0, plot["ready_at"] - now) / total
    filled = min(width, int(done * width))
    return ":green_square:" * filled + ":white_large_square:" * (width - filled)
