from yaml import safe_load, safe_dump
import os
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

# NOTE: `ItemConfig` overrides the items default config, e.g. price
class ItemConfig(BaseModel):
    # all collect time in seconds

    model_config = ConfigDict(from_attributes=True)
    id: str
    price: int
    level_requirement: int

class EmailConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    email_host: str = "smtp.gmail.com"
    email_port: int = 587

class StatusConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    type: Literal["playing", "streaming", "listening", "watching", "competing", "custom"] = "playing"
    name: str
    url: str | None = None

    @model_validator(mode="after")
    def check_streaming_url(self) -> "StatusConfig":
        if self.type == "streaming" and not self.url:
            raise ValueError(f"Streaming status '{self.name}' needs a url")
        return self

class ArcTier(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    min_members: int  # active arc members (from rubric) needed for this tier
    annual_grant_limit: int  # activities & asset grants per year
    printing_allowance: int  # secretarial allowance per year

class ArcConfig(BaseModel):
    # arc.unsw.edu.au/clubs/club-forms/grants, check these each year
    model_config = ConfigDict(from_attributes=True)
    tiers: list[ArcTier] = [
        ArcTier(name="Bronze", min_members=5, annual_grant_limit=1500, printing_allowance=150),
        ArcTier(name="Silver", min_members=75, annual_grant_limit=2500, printing_allowance=225),
        ArcTier(name="Gold", min_members=250, annual_grant_limit=4000, printing_allowance=405),
    ]
    # activity grants cover about this share of event expenses, used to estimate what spending will claim
    grant_expense_share: float = 0.5
    # income category grants are recorded under in /transactions
    grant_category: str = "Arc Grants"
    # warn once projected grants pass this share of the annual limit
    grant_warn_at: float = 0.85

class JobConfig(BaseModel):
    level: int
    pay: tuple[int, int]  # coins per shift, min and max

class EconomyConfig(BaseModel):
    daily_cooldown_hours: float = 24
    weekly_cooldown_days: float = 7
    work_cooldown_minutes: float = 60
    forage_cooldown_minutes: float = 5  # fish, hunt and dig
    daily_reward: int = 100
    daily_streak_bonus: int = 20  # extra per day in a row
    max_streak_days: int = 30  # streak bonus stops growing after this
    weekly_reward: int = 1500
    unemployed_pay: tuple[int, int] = (20, 60)
    pay_per_level: int = 5
    jobs: dict[str, JobConfig] = {
        "barista": JobConfig(level=0, pay=(50, 120)),
        "tutor": JobConfig(level=3, pay=(100, 200)),
        "events director": JobConfig(level=6, pay=(180, 320)),
        "treasurer": JobConfig(level=10, pay=(300, 500)),
        "president": JobConfig(level=15, pay=(500, 800)),
    }
    prestige_level: int = 15
    prestige_bonus: float = 0.10  # extra earnings per prestige
    prestige_cost_step: int = 50_000  # coins needed grows by this each prestige
    rare_loot_weight: float = 3  # loot this rare or rarer gets doubled by a lucky charm
    heist_cooldown_hours: float = 2
    heist_lobby_seconds: int = 60
    heist_stake: int = 500
    heist_min_target_bank: int = 1000
    heist_base_chance: float = 0.25
    heist_chance_per_member: float = 0.10
    heist_max_chance: float = 0.80
    heist_steal_share: tuple[float, float] = (0.10, 0.30)  # of the target's bank
    lottery_ticket_cost: int = 100
    lottery_max_tickets_per_buy: int = 100
    lottery_draw_hour: int = 20  # sydney time
    trivia_rewards: dict[str, int] = {"easy": 50, "medium": 100, "hard": 200}
    trivia_seconds: int = 20
    trivia_cooldown_seconds: int = 30
    geoguess_seconds: int = 60
    geoguess_cooldown_seconds: int = 30
    geoguess_max_coins: int = 150  # for a perfect guess, drops off w/ distance
    wikiguess_reward: int = 100
    wikiguess_seconds: int = 30
    wikiguess_cooldown_seconds: int = 30

class PetConfig(BaseModel):
    cost: int
    bonus: float  # extra earnings while fed
    emoji: str
    health: int
    attack: int
    speed: int  # faster pets swing first

class PetsConfig(BaseModel):
    types: dict[str, PetConfig] = {
        "bunny": PetConfig(cost=1000, bonus=0.05, emoji="🐰", health=75, attack=11, speed=20),
        "frog": PetConfig(cost=1500, bonus=0.08, emoji="🐸", health=85, attack=12, speed=16),
        "cat": PetConfig(cost=2000, bonus=0.10, emoji="🐱", health=90, attack=14, speed=18),
        "dog": PetConfig(cost=3500, bonus=0.15, emoji="🐶", health=120, attack=12, speed=12),
        "owl": PetConfig(cost=4500, bonus=0.18, emoji="🦉", health=95, attack=14, speed=17),
        "fox": PetConfig(cost=6000, bonus=0.20, emoji="🦊", health=95, attack=16, speed=15),
        "shark": PetConfig(cost=10000, bonus=0.25, emoji="🦈", health=125, attack=16, speed=11),
        "unicorn": PetConfig(cost=15000, bonus=0.30, emoji="🦄", health=120, attack=17, speed=14),
        "dragon": PetConfig(cost=25000, bonus=0.35, emoji="🐉", health=140, attack=18, speed=9),
    }
    food_cost: int = 50
    full_hours: float = 24  # a fed pet gives its bonus this long
    hungry_attack: float = 0.85
    level_every_wins: int = 5
    level_bonus: float = 0.03  # per level
    max_level: int = 10
    crit_chance: float = 0.10
    crit_multiplier: float = 1.5
    dodge_chance: float = 0.08
    max_rounds: int = 30
    max_bet: int = 10_000
    fight_cooldown_seconds: int = 60
    challenge_seconds: int = 60

class CropConfig(BaseModel):
    emoji: str
    seed_cost: int
    grow_minutes: float
    sell: int
    level: int

class FarmConfig(BaseModel):
    crops: dict[str, CropConfig] = {
        "wheat": CropConfig(emoji="🌾", seed_cost=10, grow_minutes=5, sell=18, level=0),
        "carrot": CropConfig(emoji="🥕", seed_cost=25, grow_minutes=15, sell=55, level=1),
        "strawberry": CropConfig(emoji="🍓", seed_cost=60, grow_minutes=30, sell=140, level=3),
        "pumpkin": CropConfig(emoji="🎃", seed_cost=150, grow_minutes=60, sell=330, level=5),
        "dragonfruit": CropConfig(emoji="🐉", seed_cost=500, grow_minutes=180, sell=1200, level=8),
    }
    start_plots: int = 3
    max_plots: int = 9
    plot_base_cost: int = 500  # first extra plot, doubles each time after
    water_speedup: float = 0.25
    golden_chance: float = 0.02
    golden_multiplier: int = 10

class SlotSymbolConfig(BaseModel):
    emoji: str
    weight: float
    multiplier: int  # for three in a row

class GamblingConfig(BaseModel):
    min_bet: int = 10
    slot_symbols: list[SlotSymbolConfig] = [
        SlotSymbolConfig(emoji=":cherries:", weight=40, multiplier=3),
        SlotSymbolConfig(emoji=":lemon:", weight=30, multiplier=5),
        SlotSymbolConfig(emoji=":bell:", weight=18, multiplier=10),
        SlotSymbolConfig(emoji=":gem:", weight=9, multiplier=25),
        SlotSymbolConfig(emoji=":transgender_flag:", weight=3, multiplier=100),
    ]
    slots_two_of_a_kind: float = 1  # times the bet, 1 gives the bet back
    horse_payout: float = 4.75  # fair is 5 with 5 horses
    horse_track_length: int = 24
    life_payout: float = 1.9  # fair is 2
    life_size: int = 12
    life_generations: int = 30
    life_seed_density: float = 0.4
    # where /gambling fight starts looking for one new character and stage per fight: archive.org searches or
    # items (archive.org/details/<id>), mediafire/google drive files, direct .zip/.rar/.7z urls, or web pages.
    # pages are crawled: links on the same site or to any site with mugen in its name get visited later
    fight_character_links: list[str] = [
        *(f"https://archive.org/search?query=mugen+{q}" for q in (
            "characters", "street+fighter", "kof", "snk", "capcom", "marvel", "mortal+kombat", "tekken",
            "guilty+gear", "melty+blood", "anime", "jump", "dragon+ball", "naruto", "bleach", "one+piece",
            "hunter+x+hunter", "one+punch+man", "demon+slayer", "sailor+moon", "pokemon", "touhou", "megaman",
            "cartoon")),
        "https://archive.org/search?query=subject:mugen", "https://archive.org/search?query=subject:mugen",
        "https://archive.org/search?query=ikemen", "https://archive.org/search?query=mugen+char",
        *["https://www.mugendb.com/feeds/posts/default"] * 6,
        *(f"https://www.mugendb.com/feeds/posts/default?q={q}" for q in (
            "jujutsu", "gojo", "sukuna", "jojo", "saitama", "one+punch", "demon+slayer", "naruto", "bleach",
            "dragon+ball", "one+piece", "hunter+x+hunter", "street+fighter", "kof")),
        "https://network.mugenguild.com/pots/chars.html", "https://network.mugenguild.com/pots/hosted.html",
        *["https://mugenfreeforall.com/rss/2-mffa-~-releases.xml/"] * 3,
        "https://mugenfreeforall.com/forum/376-character-wing/",
    ]
    fight_stage_links: list[str] = [
        "https://archive.org/search?query=mugen+stages", "https://archive.org/search?query=mugen+stage",
        "https://archive.org/search?query=mugen", "https://www.mugendb.com/feeds/posts/default?q=stage",
        "https://mugenfreeforall.com/rss/2-mffa-~-releases.xml/",
    ]

class GamesConfig(BaseModel):
    poker_turn_seconds: int = 60
    poker_next_hand_seconds: int = 10
    mafia_night_seconds: int = 60
    mafia_day_seconds: int = 90
    one_turn_seconds: int = 45

class AdventureConfig(BaseModel):
    max_turns: int = 25
    max_items: int = 10
    max_coins_per_turn: int = 50
    max_coins_per_run: int = 300
    victory_bonus: int = 200
    start_cooldown_minutes: float = 5
    idle_minutes: float = 10
    max_relics: int = 50

class LimitsConfig(BaseModel):
    max_reminders: int = 25
    reminder_max_days: int = 365
    qotd_default_time: str = "21:00"

class Config(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    short_cooldown: int = 5
    medium_cooldown: int = 20
    long_cooldown: int = 40

    base_currency_reward: int = 1
    
    message_xp_reward : int = 5
    base_tycoon_xp_reward : int = 10
    base_rob_xp_reward : int = 5

    items: list[ItemConfig] = []

    arc: ArcConfig = ArcConfig()
    economy: EconomyConfig = EconomyConfig()
    pets: PetsConfig = PetsConfig()
    farm: FarmConfig = FarmConfig()
    gambling: GamblingConfig = GamblingConfig()
    games: GamesConfig = GamesConfig()
    adventure: AdventureConfig = AdventureConfig()
    limits: LimitsConfig = LimitsConfig()

    keywords: list[str] = [":3"]

    email_config :EmailConfig = EmailConfig()

    # discord statuses to rotate through every `status_rotation_minutes`
    status_rotation_minutes : float = Field(default=5, gt=0)
    statuses : list[StatusConfig] = [
        StatusConfig(type="streaming", name="swag", url="https://www.youtube.com/watch?v=XYAHNJZ76is"),
    ]
    log_img_url : str = "https://media3.giphy.com/media/v1.Y2lkPTc5MGI3NjExamloY3ozdXRndXU2NG5lbzRpcGZkemJzYTA2bmw3bjRtZGdyNHdtMyZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/Zjo1U1Ru0k9qM/giphy.gif"

config: Config

# config created if doesnt exist
if not os.path.exists("config.yml"):
    with open("config.yml", "w", encoding="utf-8") as f:
        safe_dump(Config().model_dump(), stream=f, sort_keys=False)  # keep crop/shop order

with open("config.yml", "r", encoding="utf-8") as f:
    data: dict = safe_load(f)
    assert isinstance(data, dict)
    config = Config.model_validate(data)
