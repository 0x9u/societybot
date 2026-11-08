import random
from dataclasses import dataclass

from config import config

_pets = config.pets
# pet type -> (health, attack, speed); speed decides who swings first each round
PET_STATS = {name: (p.health, p.attack, p.speed) for name, p in _pets.types.items()}
HUNGRY_ATTACK = _pets.hungry_attack
LEVEL_EVERY_WINS = _pets.level_every_wins
LEVEL_BONUS = _pets.level_bonus  # per level
MAX_LEVEL = _pets.max_level
CRIT_CHANCE, CRIT_MULTIPLIER = _pets.crit_chance, _pets.crit_multiplier
DODGE_CHANCE = _pets.dodge_chance
MAX_ROUNDS = _pets.max_rounds
MAX_BET = _pets.max_bet


def level_for(wins: int) -> int:
    return min(MAX_LEVEL, 1 + wins // LEVEL_EVERY_WINS)


@dataclass
class Fighter:
    name: str
    kind: str
    max_hp: int
    attack: float
    speed: int
    hp: float = 0

    def __post_init__(self):
        self.hp = self.max_hp

def fighter(name: str, kind: str, wins: int, fed: bool) -> Fighter:
    hp, attack, speed = PET_STATS[kind]
    boost = 1 + LEVEL_BONUS * (level_for(wins) - 1)
    return Fighter(name, kind, round(hp * boost), attack * boost * (1 if fed else HUNGRY_ATTACK), speed)


def fight(a: Fighter, b: Fighter, rng=random) -> tuple[list[tuple[float, float, str]], int]:
    # (frames of (a hp, b hp, what happened), winner: 0 for a, 1 for b)
    frames = [(a.hp, b.hp, f"**{a.name}** and **{b.name}** square up!")]
    for _ in range(MAX_ROUNDS):
        # equal speed is a coin flip, so neither side is favoured
        order = [a, b] if a.speed > b.speed or (a.speed == b.speed and rng.random() < 0.5) else [b, a]
        for attacker in order:
            defender = b if attacker is a else a
            if rng.random() < DODGE_CHANCE:
                line = f"**{defender.name}** dodges **{attacker.name}**!"
            else:
                damage = attacker.attack * rng.uniform(0.8, 1.2)
                crit = rng.random() < CRIT_CHANCE
                damage *= CRIT_MULTIPLIER if crit else 1
                defender.hp = max(0.0, defender.hp - damage)
                line = f"**{attacker.name}** hits **{defender.name}** for {damage:.0f}" + (" :boom: critical!" if crit else "")
            frames.append((a.hp, b.hp, line))
            if defender.hp <= 0:
                return frames, 0 if defender is b else 1
    # nobody went down, whoever has more health left (as a share) wins
    return frames, 0 if a.hp / a.max_hp >= b.hp / b.max_hp else 1


def health_bar(hp: float, max_hp: int, width: int = 12) -> str:
    filled = round(width * hp / max_hp) if hp > 0 else 0
    return ":green_square:" * filled + ":black_large_square:" * (width - filled) + f" {hp:.0f}/{max_hp}"
