from dataclasses import dataclass, field

from .cards import Card, PokerHand
from .joker_types import JokerCard


@dataclass
class Round:
    cards_played: list[Card]
    cards_held_in_hand: list[Card]
    jokers: list[JokerCard]
    planet_levels: dict[PokerHand, int] = field(default_factory=dict)
