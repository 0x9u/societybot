from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Suit(Enum):
    SPADES = "Spades"
    HEARTS = "Hearts"
    DIAMONDS = "Diamonds"
    CLUBS = "Clubs"

    @property
    def color(self) -> "SuitColor":
        if self in (Suit.HEARTS, Suit.DIAMONDS):
            return SuitColor.RED
        return SuitColor.BLACK

    @property
    def symbol(self) -> str:
        return {
            Suit.SPADES: "♠",
            Suit.HEARTS: "♥",
            Suit.DIAMONDS: "♦",
            Suit.CLUBS: "♣",
        }[self]

class SuitColor(Enum):
    RED = "Red"
    BLACK = "Black"


class Rank(Enum):
    TWO = "2"
    THREE = "3"
    FOUR = "4"
    FIVE = "5"
    SIX = "6"
    SEVEN = "7"
    EIGHT = "8"
    NINE = "9"
    TEN = "10"
    JACK = "J"
    QUEEN = "Q"
    KING = "K"
    ACE = "A"

    @property
    def order(self) -> int:
        # 0..12, used for sorting consecutive ranks
        order_map = {r: i for i, r in enumerate(_RANKS_ORDER)}
        return order_map[self]

    @property
    def rank_value(self) -> float:
        # the chip value contributed when this rank scores
        return {
            Rank.TWO: 2.0, Rank.THREE: 3.0, Rank.FOUR: 4.0, Rank.FIVE: 5.0,
            Rank.SIX: 6.0, Rank.SEVEN: 7.0, Rank.EIGHT: 8.0, Rank.NINE: 9.0,
            Rank.TEN: 10.0, Rank.JACK: 10.0, Rank.QUEEN: 10.0, Rank.KING: 10.0,
            Rank.ACE: 11.0,
        }[self]

    @property
    def is_face(self) -> bool:
        return self in (Rank.JACK, Rank.QUEEN, Rank.KING)


_RANKS_ORDER = [
    Rank.TWO, Rank.THREE, Rank.FOUR, Rank.FIVE, Rank.SIX,
    Rank.SEVEN, Rank.EIGHT, Rank.NINE, Rank.TEN,
    Rank.JACK, Rank.QUEEN, Rank.KING, Rank.ACE,
]

ALL_RANKS = list(_RANKS_ORDER)
ALL_SUITS = [Suit.SPADES, Suit.HEARTS, Suit.DIAMONDS, Suit.CLUBS]


class Enhancement(Enum):
    BONUS = "Bonus"      # +30 chips
    MULT = "Mult"        # +4 mult
    GLASS = "Glass"      # x2 mult
    STEEL = "Steel"      # x1.5 mult while held in hand
    WILD = "Wild"        # counts as any suit


class Edition(Enum):
    FOIL = "Foil"            # +50 chips
    HOLOGRAPHIC = "Holographic"  # +10 mult
    POLYCHROME = "Polychrome"    # x1.5 mult


@dataclass(frozen=True)
class Card:
    rank: Rank
    suit: Suit
    enhancement: Optional[Enhancement] = None
    edition: Optional[Edition] = None

    def __str__(self) -> str:
        # still here because we require discord.Bot to fetch bots emojis
        out = f"{self.rank.value}{self.suit.symbol}"
        if self.enhancement:
            out += f"({self.enhancement.value[0]})"
        if self.edition:
            out += f"[{self.edition.value[0]}]"
        return out

    def short(self) -> str:
        return f"{self.rank.value}{self.suit.symbol}"


class PokerHand(Enum):
    FLUSH_FIVE = "Flush Five"
    FLUSH_HOUSE = "Flush House"
    FIVE_OF_A_KIND = "Five of a Kind"
    STRAIGHT_FLUSH = "Straight Flush"
    FOUR_OF_A_KIND = "Four of a Kind"
    FULL_HOUSE = "Full House"
    FLUSH = "Flush"
    STRAIGHT = "Straight"
    THREE_OF_A_KIND = "Three of a Kind"
    TWO_PAIR = "Two Pair"
    PAIR = "Pair"
    HIGH_CARD = "High Card"
