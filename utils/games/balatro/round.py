from dataclasses import dataclass

from .cards import Card
from .joker_types import JokerCard


@dataclass
class Round:
    cards_played: list[Card]
    cards_held_in_hand: list[Card]
    jokers: list[JokerCard]
