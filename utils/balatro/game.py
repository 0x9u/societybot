import random
from dataclasses import dataclass, field
from enum import Enum

from .cards import (
    ALL_RANKS, ALL_SUITS, Card,
    PokerHand
)
from .deck import Deck
from .joker_types import Joker, JokerCard
from .pokerhand import calculate_base_score
from .round import Round
from .scoring import get_score

class DeckType(Enum):
    # see the desccription for starting effects
    RED = "Red Deck"
    BLUE = "Blue Deck"
    YELLOW = "Yellow Deck"
    GREEN = "Green Deck"
    BLACK = "Black Deck"


@dataclass
class DeckConfig:
    name: str
    description: str
    bonus_hands: int = 0
    bonus_discards: int = 0
    bonus_money: int = 0
    bonus_joker_slots: int = 0
    extra_money_per_hand: int = 0


DECK_CONFIGS: dict[DeckType, DeckConfig] = {
    DeckType.RED:    DeckConfig("Red Deck", "+1 discard per blind", bonus_discards=1),
    DeckType.BLUE:   DeckConfig("Blue Deck", "+1 hand per blind", bonus_hands=1),
    DeckType.YELLOW: DeckConfig("Yellow Deck", "Start with $10 extra", bonus_money=10),
    DeckType.GREEN:  DeckConfig("Green Deck", "+$2 per leftover hand at blind end", extra_money_per_hand=2),
    DeckType.BLACK:  DeckConfig("Black Deck", "+1 joker slot, -1 hand per blind",
                                bonus_joker_slots=1, bonus_hands=-1),
}

class BlindKind(Enum):
    SMALL = "Small Blind"
    BIG = "Big Blind"
    BOSS = "Boss Blind"


# random aaah numbers
_BASE_BLIND_TARGETS = [300, 800, 2000, 5000, 11000, 20000, 35000, 50000]
_BLIND_MULTS = {BlindKind.SMALL: 1.0, BlindKind.BIG: 1.5, BlindKind.BOSS: 2.0}
_BLIND_REWARDS = {BlindKind.SMALL: 3, BlindKind.BIG: 4, BlindKind.BOSS: 5}


def blind_target(ante: int, kind: BlindKind) -> int:
    base = _BASE_BLIND_TARGETS[min(ante - 1, len(_BASE_BLIND_TARGETS) - 1)]
    return int(base * _BLIND_MULTS[kind])

class ShopItemKind(Enum):
    JOKER = "Joker"
    PLANET = "Planet"


@dataclass
class ShopItem:
    kind: ShopItemKind
    cost: int
    joker: Joker | None = None
    planet_target: PokerHand | None = None  # which hand the planet upgrades

    @property
    def display_name(self) -> str:
        if self.kind == ShopItemKind.JOKER:
            assert self.joker is not None
            return f"{self.joker.value} (${self.cost})"
        assert self.planet_target is not None
        return f"Planet: {self.planet_target.value} (${self.cost})"


_SHOP_JOKER_POOL: list[Joker] = [
    Joker.JOKER, Joker.GREEDY_JOKER, Joker.LUSTY_JOKER, Joker.WRATHFUL_JOKER,
    Joker.GLUTTONOUS_JOKER, Joker.JOLLY_JOKER, Joker.ZANY_JOKER, Joker.MAD_JOKER,
    Joker.CRAZY_JOKER, Joker.DROLL_JOKER, Joker.SLY_JOKER, Joker.WILY_JOKER,
    Joker.CLEVER_JOKER, Joker.DEVIOUS_JOKER, Joker.CRAFTY_JOKER, Joker.ABSTRACT_JOKER,
    Joker.RAISED_FIST, Joker.FIBONACCI, Joker.SCARY_FACE, Joker.EVEN_STEVEN,
    Joker.ODD_TODD, Joker.PHOTOGRAPH, Joker.SMILEY_FACE, Joker.BARON,
    Joker.BLACKBOARD, Joker.FLOWER_POT, Joker.FOUR_FINGERS, Joker.SHORTCUT,
    Joker.MIME, Joker.PAREIDOLIA, Joker.SPLASH, Joker.SMEARED_JOKER,
    Joker.BLUEPRINT, Joker.SOCK_AND_BUSKIN,
]

_PLANET_HAND_POOL: list[PokerHand] = [
    PokerHand.PAIR, PokerHand.TWO_PAIR, PokerHand.THREE_OF_A_KIND,
    PokerHand.STRAIGHT, PokerHand.FLUSH, PokerHand.FULL_HOUSE,
    PokerHand.FOUR_OF_A_KIND, PokerHand.STRAIGHT_FLUSH,
    PokerHand.FIVE_OF_A_KIND, PokerHand.FLUSH_HOUSE, PokerHand.FLUSH_FIVE,
    PokerHand.HIGH_CARD,
]

# planet cards, (chips_added_per_level, mult_added_per_level)
PLANET_LEVEL_BONUS: dict[PokerHand, tuple[float, float]] = {
    PokerHand.HIGH_CARD: (10.0, 1.0),
    PokerHand.PAIR: (15.0, 1.0),
    PokerHand.TWO_PAIR: (20.0, 1.0),
    PokerHand.THREE_OF_A_KIND: (20.0, 2.0),
    PokerHand.STRAIGHT: (30.0, 3.0),
    PokerHand.FLUSH: (15.0, 2.0),
    PokerHand.FULL_HOUSE: (25.0, 2.0),
    PokerHand.FOUR_OF_A_KIND: (30.0, 3.0),
    PokerHand.STRAIGHT_FLUSH: (40.0, 4.0),
    PokerHand.FIVE_OF_A_KIND: (35.0, 3.0),
    PokerHand.FLUSH_HOUSE: (40.0, 4.0),
    PokerHand.FLUSH_FIVE: (50.0, 3.0),
}


@dataclass
class GameState:
    user_id: int
    deck_type: DeckType

    # economy
    money: int = 4

    # progression
    ante: int = 1
    current_blind: BlindKind = BlindKind.SMALL
    blind_score: float = 0.0

    # per-blind state
    hands_left: int = 4
    discards_left: int = 3
    hand_size: int = 8

    # joker slots
    joker_slot_limit: int = 5
    jokers: list[JokerCard] = field(default_factory=list)

    # the run's full deck of playing cards
    full_deck: list[Card] = field(default_factory=list)
    # cards currently shuffled into the draw pile
    draw_pile: list[Card] = field(default_factory=list)
    # cards in the player's hand
    hand: list[Card] = field(default_factory=list)

    # planet upgrades: hand_type -> level (level 1 = base)
    planet_levels: dict[PokerHand, int] = field(default_factory=dict)

    # shop
    in_shop: bool = False
    shop_items: list[ShopItem] = field(default_factory=list)
    reroll_cost: int = 5

    # game flow
    won: bool = False
    lost: bool = False

    # per-blind UI selection (indices into self.hand)
    selected_indices: list[int] = field(default_factory=list)

    # history (for the UI tracker)
    last_score: tuple[float, float, float] | None = None  # (chips, mult, total)
    last_log: list[str] = field(default_factory=list)
    last_hand_played: PokerHand | None = None

    @classmethod
    def new_run(cls, user_id: int, deck_type: DeckType) -> "GameState":
        cfg = DECK_CONFIGS[deck_type]
        gs = cls(user_id=user_id, deck_type=deck_type)
        gs.money = 4 + cfg.bonus_money
        gs.hands_left = max(1, 4 + cfg.bonus_hands)
        gs.discards_left = max(0, 3 + cfg.bonus_discards)
        gs.joker_slot_limit = 5 + cfg.bonus_joker_slots

        gs.full_deck = [Card(r, s) for s in ALL_SUITS for r in ALL_RANKS]
        gs._reshuffle_for_blind()
        return gs

    def _reshuffle_for_blind(self) -> None:
        self.draw_pile = list(self.full_deck)
        random.shuffle(self.draw_pile)
        self.hand = []
        self.selected_indices = []
        self.draw_to_hand_size()

    def draw_to_hand_size(self) -> None:
        while len(self.hand) < self.hand_size and self.draw_pile:
            self.hand.append(self.draw_pile.pop())
        self.selected_indices = [i for i in self.selected_indices if i < len(self.hand)]

    def toggle_select(self, index: int) -> bool:
        if index < 0 or index >= len(self.hand):
            return False
        if index in self.selected_indices:
            self.selected_indices.remove(index)
            return True
        if len(self.selected_indices) >= 5:
            return False
        self.selected_indices.append(index)
        return True

    def clear_selection(self) -> None:
        self.selected_indices = []

    def play_selected(self) -> tuple[float, float, float, list[str], PokerHand]:
        if not self.selected_indices:
            raise ValueError("No cards selected")
        if self.hands_left <= 0:
            raise ValueError("No hands left")

        played = [self.hand[i] for i in sorted(self.selected_indices)]
        held = [c for i, c in enumerate(self.hand) if i not in self.selected_indices]

        round_obj = Round(cards_played=played, cards_held_in_hand=held, jokers=self.jokers)
        chips, mult, log = get_score(round_obj)

        # apply planet upgrades to the hand type that was played
        played_hand, _, _ = calculate_base_score(Deck(played), self.jokers)
        level = self.planet_levels.get(played_hand, 1)
        if level > 1:
            extra_chips, extra_mult = PLANET_LEVEL_BONUS[played_hand]
            bonus_c = extra_chips * (level - 1)
            bonus_m = extra_mult * (level - 1)
            chips += bonus_c
            mult += bonus_m
            log.append(f"Planet bonus ({played_hand.value} Lv {level}): +{bonus_c:g} Chips, +{bonus_m:g} Mult")

        total = int(chips * mult)

        self.blind_score += total
        self.hands_left -= 1
        self.last_score = (chips, mult, float(total))
        self.last_log = log
        self.last_hand_played = played_hand

        # remove played cards from hand and draw back up
        played_indices = sorted(self.selected_indices, reverse=True)
        for i in played_indices:
            self.hand.pop(i)
        self.selected_indices = []
        self.draw_to_hand_size()

        return chips, mult, float(total), log, played_hand

    def discard_selected(self) -> int:
        if not self.selected_indices:
            raise ValueError("No cards selected")
        if self.discards_left <= 0:
            raise ValueError("No discards left")

        n = len(self.selected_indices)
        for i in sorted(self.selected_indices, reverse=True):
            self.hand.pop(i)
        self.selected_indices = []
        self.discards_left -= 1
        self.draw_to_hand_size()
        return n

    def current_target(self) -> int:
        return blind_target(self.ante, self.current_blind)

    def check_blind_clear(self) -> bool:
        return self.blind_score >= self.current_target()

    def check_blind_failed(self) -> bool:
        return self.hands_left <= 0 and self.blind_score < self.current_target()

    def cash_out(self) -> int:
        reward = _BLIND_REWARDS[self.current_blind]
        interest = min(self.money // 5, 5)
        cfg = DECK_CONFIGS[self.deck_type]

        per_hand = 1 + cfg.extra_money_per_hand
        hand_bonus = self.hands_left * per_hand

        total = reward + interest + hand_bonus
        self.money += total
        return total

    def advance_blind(self) -> None:
        if self.current_blind == BlindKind.SMALL:
            self.current_blind = BlindKind.BIG
        elif self.current_blind == BlindKind.BIG:
            self.current_blind = BlindKind.BOSS
        else:
            # boss cleared -> next ante
            self.ante += 1
            self.current_blind = BlindKind.SMALL
            if self.ante > 8:
                self.won = True
                return

        # reset for next blind
        cfg = DECK_CONFIGS[self.deck_type]
        self.hands_left = max(1, 4 + cfg.bonus_hands)
        self.discards_left = max(0, 3 + cfg.bonus_discards)
        self.blind_score = 0.0
        self._reshuffle_for_blind()
        self.in_shop = False

    def open_shop(self) -> None:
        self.in_shop = True
        self.reroll_cost = 5
        self.refresh_shop()

    def refresh_shop(self) -> None:
        items: list[ShopItem] = []

        for _ in range(2):
            j = random.choice(_SHOP_JOKER_POOL)
            items.append(ShopItem(kind=ShopItemKind.JOKER, cost=random.randint(4, 7), joker=j))

        h = random.choice(_PLANET_HAND_POOL)
        items.append(ShopItem(kind=ShopItemKind.PLANET, cost=3, planet_target=h))
        self.shop_items = items

    def buy_item(self, index: int) -> tuple[bool, str]:
        if index < 0 or index >= len(self.shop_items):
            return False, "Invalid item"
        item = self.shop_items[index]
        if self.money < item.cost:
            return False, "Not enough money"

        if item.kind == ShopItemKind.JOKER:
            if len(self.jokers) >= self.joker_slot_limit:
                return False, "No joker slots left"
            assert item.joker is not None
            self.money -= item.cost
            self.jokers.append(JokerCard(joker=item.joker))
            self.shop_items.pop(index)
            return True, f"Bought {item.joker.value}"

        self.money -= item.cost
        target = item.planet_target
        assert target is not None
        self.planet_levels[target] = self.planet_levels.get(target, 1) + 1
        self.shop_items.pop(index)
        return True, f"{target.value} levelled up to {self.planet_levels[target]}"

    def reroll(self) -> tuple[bool, str]:
        if self.money < self.reroll_cost:
            return False, "Not enough money to reroll"
        self.money -= self.reroll_cost
        self.reroll_cost += 1
        self.refresh_shop()
        return True, "Shop rerolled"

    def sell_joker(self, index: int) -> tuple[bool, str]:
        if index < 0 or index >= len(self.jokers):
            return False, "Invalid joker"
        sold = self.jokers.pop(index)
        self.money += 3
        return True, f"Sold {sold.joker.value} for $3"
