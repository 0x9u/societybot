import random
from typing import Any
from dataclasses import dataclass, field

RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]
MAX_HANDS = 4
DEALER_STANDS_ON = 17

def draw(rng: Any = random) -> str:
    # an endless shoe, every card equally likely
    return rng.choice(RANKS) + rng.choice(SUITS)

def rank(card: str) -> str:
    return card[:-1]

def card_value(card: str) -> int:
    r = rank(card)
    return 11 if r == "A" else 10 if r in ("J", "Q", "K") else int(r)

def hand_value(cards: list[str]) -> int:
    total = sum(card_value(c) for c in cards)
    aces = sum(rank(c) == "A" for c in cards)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total

def is_blackjack(cards: list[str]) -> bool:
    return len(cards) == 2 and hand_value(cards) == 21


@dataclass
class Hand:
    cards: list[str]
    bet: int
    done: bool = False
    doubled: bool = False
    # a 21 on a split hand isn't a natural blackjack
    from_split: bool = False

    @property
    def value(self) -> int:
        return hand_value(self.cards)

    @property
    def bust(self) -> bool:
        return self.value > 21

def can_split(hands: list[Hand], hand: Hand) -> bool:
    return (len(hand.cards) == 2 and len(hands) < MAX_HANDS
            and card_value(hand.cards[0]) == card_value(hand.cards[1]))

def split(hand: Hand, rng: Any = random) -> tuple[Hand, Hand]:
    first = Hand([hand.cards[0], draw(rng)], hand.bet, from_split=True)
    second = Hand([hand.cards[1], draw(rng)], hand.bet, from_split=True)
    # split aces only get one card each
    if rank(hand.cards[0]) == "A":
        first.done = second.done = True
    return first, second

def dealer_play(cards: list[str], rng: Any = random) -> list[str]:
    cards = cards[:]
    while hand_value(cards) < DEALER_STANDS_ON:
        cards.append(draw(rng))
    return cards

def payout(hand: Hand, dealer: list[str]) -> int:
    # coins returned for this hand (its bet is already with the house)
    natural = is_blackjack(hand.cards) and not hand.from_split
    if hand.bust:
        return 0
    if natural and not is_blackjack(dealer):
        return int(hand.bet * 2.5)
    if is_blackjack(dealer) and not natural:
        return 0
    dealer_value = hand_value(dealer)
    if dealer_value > 21 or hand.value > dealer_value:
        return hand.bet * 2
    return hand.bet if hand.value == dealer_value else 0


@dataclass
class Round:
    bet: int
    rng: random.Random | None = None
    hands: list[Hand] = field(default_factory=list)
    dealer: list[str] = field(default_factory=list)
    active: int = 0
    surrendered: bool = False

    def __post_init__(self):
        rng = self.rng or random
        self.hands = [Hand([draw(rng), draw(rng)], self.bet)]
        self.dealer = [draw(rng), draw(rng)]
        # a natural on either side ends it straight away
        if is_blackjack(self.hands[0].cards) or is_blackjack(self.dealer):
            self.hands[0].done = True

    @property
    def hand(self) -> Hand:
        return self.hands[self.active]

    @property
    def over(self) -> bool:
        return self.surrendered or all(h.done for h in self.hands)

    def _next(self):
        if self.hand.value >= 21:
            self.hand.done = True
        while self.active < len(self.hands) - 1 and self.hand.done:
            self.active += 1
            if self.hand.value >= 21:
                self.hand.done = True

    def hit(self):
        self.hand.cards.append(draw(self.rng or random))
        self._next()

    def stand(self):
        self.hand.done = True
        self._next()

    def double(self):
        self.hand.bet *= 2
        self.hand.doubled = True
        self.hand.cards.append(draw(self.rng or random))
        self.hand.done = True
        self._next()

    def split(self):
        first, second = split(self.hand, self.rng or random)
        self.hands[self.active:self.active + 1] = [first, second]
        self._next()

    def finish(self) -> int:
        # total coins returned to the player
        for hand in self.hands:  # settled, so a late click can't change it
            hand.done = True
        if self.surrendered:
            return self.bet // 2
        if not all(h.bust for h in self.hands):
            self.dealer = dealer_play(self.dealer, self.rng or random)
        return sum(payout(h, self.dealer) for h in self.hands)

    @property
    def can_double(self) -> bool:
        return len(self.hand.cards) == 2 and not self.hand.done

    @property
    def can_split(self) -> bool:
        return not self.hand.done and can_split(self.hands, self.hand)

    @property
    def can_surrender(self) -> bool:
        return len(self.hands) == 1 and len(self.hand.cards) == 2 and not self.hand.done
