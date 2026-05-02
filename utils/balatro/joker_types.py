from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from .cards import Edition


class Joker(Enum):
    JOKER = "Joker"
    GREEDY_JOKER = "Greedy Joker"
    LUSTY_JOKER = "Lusty Joker"
    WRATHFUL_JOKER = "Wrathful Joker"
    GLUTTONOUS_JOKER = "Gluttonous Joker"
    JOLLY_JOKER = "Jolly Joker"
    ZANY_JOKER = "Zany Joker"
    MAD_JOKER = "Mad Joker"
    CRAZY_JOKER = "Crazy Joker"
    DROLL_JOKER = "Droll Joker"
    SLY_JOKER = "Sly Joker"
    WILY_JOKER = "Wily Joker"
    CLEVER_JOKER = "Clever Joker"
    DEVIOUS_JOKER = "Devious Joker"
    CRAFTY_JOKER = "Crafty Joker"
    ABSTRACT_JOKER = "Abstract Joker"
    RAISED_FIST = "Raised Fist"
    FIBONACCI = "Fibonacci"
    SCARY_FACE = "Scary Face"
    EVEN_STEVEN = "Even Steven"
    ODD_TODD = "Odd Todd"
    PHOTOGRAPH = "Photograph"
    SMILEY_FACE = "Smiley Face"
    BARON = "Baron"
    BLACKBOARD = "Blackboard"
    FLOWER_POT = "Flower Pot"
    FOUR_FINGERS = "Four Fingers"
    SHORTCUT = "Shortcut"
    MIME = "Mime"
    PAREIDOLIA = "Pareidolia"
    SPLASH = "Splash"
    SMEARED_JOKER = "Smeared Joker"
    BLUEPRINT = "Blueprint"
    SOCK_AND_BUSKIN = "Sock and Buskin"


@dataclass
class JokerCard:
    joker: Joker
    edition: Optional[Edition] = None

    def __str__(self) -> str:
        s = self.joker.value
        if self.edition:
            s += f" [{self.edition.value}]"
        return s
