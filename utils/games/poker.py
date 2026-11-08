import random
from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations

RANKS = "23456789TJQKA"
SUITS = "♠♥♦♣"
HAND_NAMES = ["High card", "Pair", "Two pair", "Three of a kind", "Straight", "Flush",
              "Full house", "Four of a kind", "Straight flush"]
STREETS = ["preflop", "flop", "turn", "river"]
MAX_PLAYERS = 8

def show(card: str) -> str:
    return ("10" if card[0] == "T" else card[0]) + card[1]

def score5(cards: tuple[str, ...]) -> tuple[int, ...]:
    # (category, tiebreakers...), bigger beats smaller
    values = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    groups = sorted(Counter(values).items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    flush = len({c[1] for c in cards}) == 1
    unique = sorted(set(values), reverse=True)
    straight = unique[0] if len(unique) == 5 and unique[0] - unique[4] == 4 else None
    if unique == [14, 5, 4, 3, 2]:
        straight = 5  # the wheel, ace plays low
    kickers = [v for v, _ in groups[1:]]
    if straight and flush:
        return (8, straight)
    if groups[0][1] == 4:
        return (7, groups[0][0], *kickers)
    if groups[0][1] == 3 and groups[1][1] == 2:
        return (6, groups[0][0], groups[1][0])
    if flush:
        return (5, *values)
    if straight:
        return (4, straight)
    if groups[0][1] == 3:
        return (3, groups[0][0], *kickers)
    if groups[0][1] == 2 and groups[1][1] == 2:
        return (2, groups[0][0], groups[1][0], *[v for v, _ in groups[2:]])
    if groups[0][1] == 2:
        return (1, groups[0][0], *kickers)
    return (0, *values)

def best_hand(cards: list[str]) -> tuple[int, ...]:
    return max(score5(c) for c in combinations(cards, 5))

def hand_name(cards: list[str]) -> str:
    return HAND_NAMES[best_hand(cards)[0]] if len(cards) >= 5 else ""


# identity equality, two seats with the same numbers are still different people
@dataclass(eq=False)
class Seat:
    id: int
    name: str
    stack: int
    hole: list[str] = field(default_factory=list)
    bet: int = 0  # this street
    total: int = 0  # this hand
    in_hand: bool = False
    folded: bool = False
    all_in: bool = False
    acted: bool = False
    leaving: bool = False

@dataclass
class Result:
    seat: Seat
    won: int
    hand: str


class Poker:
    def __init__(self, small_blind: int, rng=random):
        self.small_blind = small_blind
        self.big_blind = 2 * small_blind
        self.rng = rng
        self.seats: list[Seat] = []
        self.dealer = -1
        self.board: list[str] = []
        self.deck: list[str] = []
        self.street: str | None = None  # None between hands
        self.current: int | None = None
        self.current_bet = 0
        self.min_raise = 0
        self.actions = 0  # bumps on every action, lets a stale turn timer notice it's stale
        self.log: list[str] = []
        self.results: list[Result] = []
        self.revealed: list[Seat] = []

    @property
    def running(self) -> bool:
        return self.street is not None

    @property
    def pot(self) -> int:
        return sum(s.total for s in self.seats)

    def seat(self, user_id: int) -> Seat | None:
        return next((s for s in self.seats if s.id == user_id), None)

    def live(self) -> list[Seat]:
        return [s for s in self.seats if s.in_hand and not s.folded]

    def to_call(self, seat: Seat) -> int:
        return min(self.current_bet - seat.bet, seat.stack)

    def turn(self) -> Seat | None:
        return self.seats[self.current] if self.running and self.current is not None else None

    def can_start(self) -> bool:
        return len([s for s in self.seats if s.stack > 0 and not s.leaving]) >= 2

    def start_hand(self):
        players = [s for s in self.seats if s.stack > 0 and not s.leaving]
        assert len(players) >= 2
        for s in self.seats:
            s.hole, s.bet, s.total = [], 0, 0
            s.in_hand, s.folded, s.all_in, s.acted = s in players, False, False, False
        self.board, self.results, self.revealed, self.log = [], [], [], []
        self.deck = [r + s for r in RANKS for s in SUITS]
        self.rng.shuffle(self.deck)
        for s in players:
            s.hole = [self.deck.pop(), self.deck.pop()]

        self.dealer = self._next_index(self.dealer, lambda s: s.in_hand)
        # heads up the dealer posts the small blind
        sb = self.dealer if len(players) == 2 else self._next_index(self.dealer, lambda s: s.in_hand)
        bb = self._next_index(sb, lambda s: s.in_hand)
        self._put(self.seats[sb], self.small_blind)
        self._put(self.seats[bb], self.big_blind)
        self.log.append(f"{self.seats[sb].name} posts {self.small_blind}, {self.seats[bb].name} posts {self.big_blind}")
        self.street = "preflop"
        self.current_bet, self.min_raise = self.big_blind, self.big_blind
        self.current = bb
        self._advance()

    def _next_index(self, start: int, ok) -> int:
        n = len(self.seats)
        for step in range(1, n + 1):
            i = (start + step) % n
            if ok(self.seats[i]):
                return i
        raise ValueError("no seat matches")

    def _put(self, seat: Seat, amount: int):
        amount = min(amount, seat.stack)
        seat.stack -= amount
        seat.bet += amount
        seat.total += amount
        if seat.stack == 0:
            seat.all_in = True

    def legal(self, seat: Seat) -> set[str]:
        if seat is not self.turn():
            return set()
        actions = {"fold"}
        actions.add("check" if self.current_bet == seat.bet else "call")
        # acted and still to act means a short all-in, which can only be called
        if not seat.acted or seat.stack <= self.current_bet - seat.bet:
            actions.add("all_in")
        if not seat.acted and seat.stack > self.current_bet - seat.bet:
            actions.add("raise")
        return actions

    def min_raise_to(self) -> int:
        return self.current_bet + self.min_raise

    def act(self, user_id: int, action: str, raise_to: int = 0) -> str | None:
        # returns an error message, or None if it worked
        seat = self.turn()
        if seat is None or seat.id != user_id:
            return "It's not your turn"
        if action not in self.legal(seat):
            return f"You can't {action.replace('_', ' ')} right now"
        if action == "raise":
            most = seat.bet + seat.stack
            if raise_to >= most:
                action = "all_in"
            elif raise_to < self.min_raise_to():
                return f"The minimum raise is to {self.min_raise_to()}"

        if action == "fold":
            seat.folded = True
            self.log.append(f"{seat.name} folds")
        elif action == "check":
            self.log.append(f"{seat.name} checks")
        elif action == "call":
            amount = self.to_call(seat)
            self._put(seat, amount)
            self.log.append(f"{seat.name} calls {amount}" + (" (all in)" if seat.all_in else ""))
        else:
            target = seat.bet + seat.stack if action == "all_in" else raise_to
            self._put(seat, target - seat.bet)
            if target > self.current_bet:
                # a short all-in still has to be called, but only a full raise sets the next minimum and reopens betting
                if target - self.current_bet >= self.min_raise:
                    for other in self.seats:
                        if other is not seat:
                            other.acted = False
                self.min_raise = max(self.min_raise, target - self.current_bet)
                self.current_bet = target
                self.log.append(f"{seat.name} {'goes all in' if seat.all_in else 'raises'} to {target}")
            else:
                self.log.append(f"{seat.name} calls {target} (all in)")
        seat.acted = True
        self.actions += 1
        self._advance()
        return None

    def leave(self, user_id: int):
        # leaving mid hand folds you, the chips you already put in stay in the pot
        seat = self.seat(user_id)
        if seat is None:
            return
        seat.leaving = True
        if self.running and seat.in_hand and not seat.folded:
            if seat is self.turn():
                self.act(user_id, "fold")
            else:
                seat.folded = True
                self.log.append(f"{seat.name} leaves the table")
                self.actions += 1
                # the player whose turn it is still has to act, only check for a walkover
                if len(live := self.live()) == 1:
                    self._award_uncontested(live[0])

    def _advance(self):
        live = self.live()
        if len(live) == 1:
            return self._award_uncontested(live[0])
        actors = [s for s in live if not s.all_in]
        pending = [s for s in actors if not s.acted or s.bet < self.current_bet]
        alone = len(actors) == 1 and actors[0].bet >= self.current_bet
        if pending and not alone:
            start = self.current if self.current is not None else self.dealer
            self.current = self._next_index(start, lambda s: s in pending)
            return
        self._end_street()

    def _end_street(self):
        for s in self.seats:
            s.bet, s.acted = 0, False
        self.current_bet, self.min_raise = 0, self.big_blind
        if self.street == "river":
            return self._showdown()
        self.street = STREETS[STREETS.index(self.street) + 1]  # type: ignore[arg-type]
        self.board += [self.deck.pop() for _ in range(3 if self.street == "flop" else 1)]
        self.current = self.dealer
        self._advance()

    def _award_uncontested(self, winner: Seat):
        pot = self.pot
        winner.stack += pot
        self.results = [Result(winner, pot, "everyone else folded")]
        self._end_hand()

    def pots(self) -> list[tuple[int, list[Seat]]]:
        # main pot and side pots: (amount, seats that can win it)
        dealt = [s for s in self.seats if s.in_hand]
        contenders = self.live()
        pots, previous = [], 0
        for level in sorted({s.total for s in contenders}):
            amount = sum(min(s.total, level) - min(s.total, previous) for s in dealt)
            pots.append((amount, [s for s in contenders if s.total >= level]))
            previous = level
        # chips folded players put in above everyone still in
        extra = sum(max(s.total - previous, 0) for s in dealt)
        if extra and pots:
            pots[-1] = (pots[-1][0] + extra, pots[-1][1])
        return pots

    def _showdown(self):
        scores = {s.id: best_hand(s.hole + self.board) for s in self.live()}
        won: dict[int, int] = {}
        for amount, eligible in self.pots():
            best = max(scores[s.id] for s in eligible)
            winners = [s for s in eligible if scores[s.id] == best]
            share, remainder = divmod(amount, len(winners))
            for i, s in enumerate(winners):
                # odd chip goes to the first winner
                won[s.id] = won.get(s.id, 0) + share + (remainder if i == 0 else 0)
        for s in self.live():
            s.stack += won.get(s.id, 0)
        self.revealed = self.live()
        self.results = [Result(s, won[s.id], HAND_NAMES[scores[s.id][0]]) for s in self.live() if won.get(s.id)]
        self._end_hand()

    def remove(self, seat: Seat):
        # between hands only; the dealer index has to keep pointing at the same place in the order
        if self.seats.index(seat) <= self.dealer:
            self.dealer -= 1
        self.seats.remove(seat)

    def _end_hand(self):
        self.street, self.current = None, None
        for s in self.seats:
            s.bet = 0
        self.actions += 1
