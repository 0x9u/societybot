from __future__ import annotations

from dataclasses import dataclass
from typing import List

from .cards import Card
from .joker_types import JokerCard


@dataclass
class Round:
    cards_played: List[Card]
    cards_held_in_hand: List[Card]
    jokers: List[JokerCard]
