import random
from dataclasses import dataclass

from config import config

HOUR = 60 * 60
DAY = 24 * HOUR
_economy = config.economy

DAILY_COOLDOWN = int(_economy.daily_cooldown_hours * HOUR)
WEEKLY_COOLDOWN = int(_economy.weekly_cooldown_days * DAY)
WORK_COOLDOWN = int(_economy.work_cooldown_minutes * 60)
FORAGE_COOLDOWN = int(_economy.forage_cooldown_minutes * 60)

WEEKLY_REWARD = _economy.weekly_reward
MAX_STREAK_BONUS = _economy.max_streak_days

def daily_reward(streak: int) -> int:
    return _economy.daily_reward + _economy.daily_streak_bonus * min(streak - 1, MAX_STREAK_BONUS)

def next_streak(streak: int, previous_ready: int, now: int) -> int:
    # claimed within a day of it becoming ready keeps the streak going
    return streak + 1 if previous_ready and now - previous_ready < DAY else 1

@dataclass(frozen=True)
class Job:
    level: int
    pay: tuple[int, int]

UNEMPLOYED_PAY = tuple(_economy.unemployed_pay)
JOBS: dict[str, Job] = {name: Job(j.level, tuple(j.pay)) for name, j in _economy.jobs.items()}  # type: ignore[misc]

def work_pay(job: str | None, level: int, rng=random) -> int:
    low, high = JOBS[job].pay if job in JOBS else UNEMPLOYED_PAY
    return rng.randint(low, high) + _economy.pay_per_level * level


@dataclass(frozen=True)
class PetType:
    cost: int
    bonus: float
    emoji: str

PETS: dict[str, PetType] = {name: PetType(p.cost, p.bonus, p.emoji) for name, p in config.pets.types.items()}
PET_FOOD_COST = config.pets.food_cost
# a pet fed within this long gives its bonus
PET_FULL_FOR = int(config.pets.full_hours * HOUR)

def pet_is_fed(fed_at: int, now: int) -> bool:
    return now - fed_at < PET_FULL_FOR

PRESTIGE_LEVEL = _economy.prestige_level
PRESTIGE_BONUS = _economy.prestige_bonus

def prestige_cost(prestige: int) -> int:
    return _economy.prestige_cost_step * (prestige + 1)

def earn_multiplier(prestige: int, pet_type: str | None, pet_fed_at: int, now: int) -> float:
    pet_bonus = PETS[pet_type].bonus if pet_type in PETS and pet_is_fed(pet_fed_at, now) else 0
    return (1 + PRESTIGE_BONUS * prestige) * (1 + pet_bonus)


# output item -> ingredients
RECIPES: dict[str, dict[str, int]] = {
    "lucky_charm": {"bottle_cap": 5, "old_boot": 1},
    "padlock": {"fossil": 2, "bottle_cap": 1},
    "femboy_outfit": {"thigh_high_socks": 1, "cat_ears": 1},
}

def missing_ingredients(inventory: dict[str, int], recipe: str, amount: int) -> dict[str, int]:
    return {item: need * amount - inventory.get(item, 0) for item, need in RECIPES[recipe].items()
            if inventory.get(item, 0) < need * amount}


HEIST_COOLDOWN = int(_economy.heist_cooldown_hours * HOUR)
HEIST_LOBBY_SECONDS = _economy.heist_lobby_seconds
HEIST_STAKE = _economy.heist_stake
HEIST_MIN_TARGET_BANK = _economy.heist_min_target_bank

def heist_chance(crew: int) -> float:
    return min(_economy.heist_base_chance + _economy.heist_chance_per_member * crew, _economy.heist_max_chance)

def heist_split(bank: int, crew: int, rng=random) -> tuple[int, int]:
    # (total stolen, each member's share), rounded down so it splits evenly
    stolen = int(bank * rng.uniform(*_economy.heist_steal_share))
    share = stolen // crew
    return share * crew, share


LOTTERY_TICKET_COST = _economy.lottery_ticket_cost
MAX_TICKETS_PER_BUY = _economy.lottery_max_tickets_per_buy

def draw_winner(tickets: dict[str, int], rng=random) -> int | None:
    if not tickets:
        return None
    return int(rng.choices(list(tickets), weights=list(tickets.values()))[0])

WORK_LINES = [
    "You served coffee at the maid cafe and earned **{coins}** coins",
    "You tutored a first year in COMP1511 and earned **{coins}** coins",
    "You handed out flyers on the main walkway and earned **{coins}** coins",
    "You ran the bake sale stall and earned **{coins}** coins",
    "You debugged the society's discord bot and earned **{coins}** coins",
]


@dataclass(frozen=True)
class Loot:
    weight: float
    message: str
    coins: tuple[int, int] = (0, 0)
    item_id: str | None = None

LOOT_TABLES: dict[str, list[Loot]] = {
    "fish": [
        Loot(30, "You caught nothing, the fish are laughing at you"),
        Loot(40, "You caught some small fish and sold them for **{coins}** coins", (20, 60)),
        Loot(15, "You reeled in a **waterlogged boot**", item_id="old_boot"),
        Loot(13, "You caught a **goldfish**", item_id="goldfish"),
        Loot(2, "Something snagged your line... **striped thigh highs**!", item_id="thigh_high_socks"),
        Loot(0.6, "The water shimmers gold. You caught a **golden koi**!", item_id="golden_koi"),
        Loot(0.08, "Your rod nearly snaps. You hauled up a **kraken tentacle**!", item_id="kraken_tentacle"),
    ],
    "hunt": [
        Loot(35, "You stepped on a twig and scared everything off"),
        Loot(40, "You found **{coins}** coins dropped on the trail", (20, 70)),
        Loot(22, "You caught a **wild rabbit**", item_id="rabbit"),
        Loot(3, "You found a **cat ear headband** caught on a branch!", item_id="cat_ears"),
        Loot(0.4, "Hoofprints lead you to a shed **unicorn horn**!", item_id="unicorn_horn"),
        Loot(0.08, "A flash of blue in the bushes... it's a **blahaj** :shark:!", item_id="blahaj"),
    ],
    "dig": [
        Loot(30, "You dug a hole and found nothing but dirt"),
        Loot(35, "You dug up **{coins}** coins", (15, 50)),
        Loot(20, "You found a **bottle cap**", item_id="bottle_cap"),
        Loot(13, "You uncovered an **ammonite fossil**", item_id="fossil"),
        Loot(2, "Your shovel hits wood. It's a **treasure chest**!", item_id="treasure_chest"),
        Loot(0.4, "You unearthed an **ancient crown**!", item_id="ancient_crown"),
        Loot(0.1, "Your shovel hits something still warm... a **meteorite**!", item_id="meteorite"),
    ],
}

RARE_WEIGHT = _economy.rare_loot_weight

def roll_loot(activity: str, rng=random, lucky: bool = False) -> tuple[Loot, int]:
    table = LOOT_TABLES[activity]
    # a lucky charm doubles the chance of rare finds
    weights = [l.weight * 2 if lucky and l.weight <= RARE_WEIGHT else l.weight for l in table]
    loot = rng.choices(table, weights=weights)[0]
    return loot, rng.randint(*loot.coins) if loot.coins[1] else 0


MIN_BET = config.gambling.min_bet

# symbol, weight, payout multiplier for three in a row
SLOT_SYMBOLS = [(s.emoji, s.weight, s.multiplier) for s in config.gambling.slot_symbols]
# the defaults give the bet back on two of a kind, ~1% house edge overall (see tests)
TWO_OF_A_KIND = config.gambling.slots_two_of_a_kind
MAX_SLOT_MULTIPLIER = max(m for _, _, m in SLOT_SYMBOLS)

def spin(rng=random) -> list[str]:
    symbols = [s for s, _, _ in SLOT_SYMBOLS]
    return rng.choices(symbols, weights=[w for _, w, _ in SLOT_SYMBOLS], k=3)

def slots_payout(reels: list[str], bet: int) -> int:
    multipliers = {s: m for s, _, m in SLOT_SYMBOLS}
    if reels[0] == reels[1] == reels[2]:
        return bet * multipliers[reels[0]]
    if len(set(reels)) == 2:
        return int(bet * TWO_OF_A_KIND)
    return 0
