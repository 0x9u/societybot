from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .cards import Card
from .joker_types import Joker


@dataclass
class CardScore:
    chips: float
    mult: float
    log: List[str] = field(default_factory=list)

    def add_chips(self, chips: float, card: Card) -> None:
        self.chips += chips
        self.log.append(f"{card.short()} +{chips:g} Chips ({self.chips:g} x {self.mult:g})")

    def add_chips_name(self, chips: float, card: Card, name: str) -> None:
        self.chips += chips
        self.log.append(f"{card.short()} {name} +{chips:g} Chips ({self.chips:g} x {self.mult:g})")

    def add_mult_name(self, mult: float, card: Card, name: str) -> None:
        self.mult += mult
        self.log.append(f"{card.short()} {name} +{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def multiply_mult_name(self, mult: float, card: Card, name: str) -> None:
        self.mult *= mult
        self.log.append(f"{card.short()} {name} x{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def multiply_mult_steel(self, card: Card) -> None:
        self.mult *= 1.5
        self.log.append(f"{card.short()} Steel x1.5 Mult ({self.chips:g} x {self.mult:g})")

    # for jokers
    def add_chips_joker(self, chips: float, joker: Joker, card: Optional[Card]) -> None:
        self.chips += chips
        c = f" {card.short()}" if card else ""
        self.log.append(f"{joker.value}{c} +{chips:g} Chips ({self.chips:g} x {self.mult:g})")

    def add_chips_joker_name(self, chips: float, joker: Joker, name: str) -> None:
        self.chips += chips
        self.log.append(f"{joker.value} {name} +{chips:g} Chips ({self.chips:g} x {self.mult:g})")

    def add_mult_joker(self, mult: float, joker: Joker, card: Optional[Card]) -> None:
        self.mult += mult
        c = f" {card.short()}" if card else ""
        self.log.append(f"{joker.value}{c} +{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def add_mult_joker_name(self, mult: float, joker: Joker, name: str) -> None:
        self.mult += mult
        self.log.append(f"{joker.value} {name} +{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def multiply_mult_joker(self, mult: float, joker: Joker, card: Optional[Card]) -> None:
        self.mult *= mult
        c = f" {card.short()}" if card else ""
        self.log.append(f"{joker.value}{c} x{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def multiply_mult_joker_name(self, mult: float, joker: Joker, name: str) -> None:
        self.mult *= mult
        self.log.append(f"{joker.value} {name} x{mult:g} Mult ({self.chips:g} x {self.mult:g})")

    def get_score(self) -> Tuple[float, float]:
        return self.chips, self.mult
