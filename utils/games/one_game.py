import random
from typing import Any
from dataclasses import dataclass, field

COLOURS = {"R": "🟥", "Y": "🟨", "G": "🟩", "B": "🟦"}
COLOUR_NAMES = {"R": "red", "Y": "yellow", "G": "green", "B": "blue"}
SKIP, REVERSE, DRAW2, WILD, WILD4 = "skip", "reverse", "+2", "wild", "wild+4"
HAND_SIZE = 7
MIN_PLAYERS, MAX_PLAYERS = 2, 10
CATCH_PENALTY = 2

@dataclass(frozen=True)
class Card:
    colour: str | None  # None for wilds
    value: str  # "0"-"9", skip, reverse, +2, wild, wild+4

    def __str__(self) -> str:
        if self.colour is None:
            return "🌈 " + ("Wild +4" if self.value == WILD4 else "Wild")
        return f"{COLOURS[self.colour]} {self.value.title() if self.value in (SKIP, REVERSE) else self.value}"

def new_deck(rng: Any = random) -> list[Card]:
    deck = []
    for colour in COLOURS:
        deck.append(Card(colour, "0"))
        for value in [*map(str, range(1, 10)), SKIP, REVERSE, DRAW2]:
            deck += [Card(colour, value)] * 2
    deck += [Card(None, WILD)] * 4 + [Card(None, WILD4)] * 4
    rng.shuffle(deck)
    return deck


@dataclass(eq=False)
class Player:
    id: int
    name: str
    hand: list[Card] = field(default_factory=list)


@dataclass
class OneGame:
    rng: random.Random | None = None
    players: list[Player] = field(default_factory=list)
    deck: list[Card] = field(default_factory=list)
    pile: list[Card] = field(default_factory=list)
    colour: str = "R"  # colour in play, a wild sets it
    turn: int = 0
    direction: int = 1
    started: bool = False
    drew: bool = False  # current player drew this turn and may only play that card or pass
    called: set[int] = field(default_factory=set)  # players who called last card
    winner: Player | None = None
    actions: int = 0  # bumps every move, lets a stale turn timer notice
    log: list[str] = field(default_factory=list)

    @property
    def top(self) -> Card:
        return self.pile[-1]

    @property
    def current(self) -> Player:
        return self.players[self.turn]

    def player(self, user_id: int) -> Player | None:
        return next((p for p in self.players if p.id == user_id), None)

    def start(self):
        rng = self.rng or random
        self.deck = new_deck(rng)
        for p in self.players:
            p.hand = [self.deck.pop() for _ in range(HAND_SIZE)]
        # first card shouldnt be an action or wild
        while not self.deck[-1].value.isdigit():
            self.deck.insert(0, self.deck.pop())
        self.pile = [self.deck.pop()]
        self.colour = self.top.colour  # type: ignore[assignment]
        self.turn = rng.randrange(len(self.players))
        self.started = True

    def _draw(self, player: Player, n: int) -> list[Card]:
        drawn = []
        for _ in range(n):
            if not self.deck:
                # reshuffle everything but the top card
                self.deck, self.pile = self.pile[:-1], self.pile[-1:]
                (self.rng or random).shuffle(self.deck)
            if not self.deck:
                break
            drawn.append(self.deck.pop())
        player.hand += drawn
        if len(player.hand) > 1:
            self.called.discard(player.id)
        return drawn

    def playable(self, card: Card) -> bool:
        return card.colour is None or card.colour == self.colour or card.value == self.top.value

    def playable_cards(self, player: Player) -> list[Card]:
        if player is not self.current or self.winner:
            return []
        cards = [player.hand[-1]] if self.drew else player.hand
        return list(dict.fromkeys(c for c in cards if self.playable(c)))

    def _next(self, steps: int = 1) -> int:
        return (self.turn + self.direction * steps) % len(self.players)

    def _end_turn(self, steps: int = 1):
        self.turn = self._next(steps)
        self.drew = False
        self.actions += 1

    def play(self, user_id: int, card: Card, colour: str | None = None) -> str | None:
        # returns an error, or None if it worked
        player = self.player(user_id)
        if player is None or player is not self.current or self.winner:
            return "It's not your turn"
        if card not in self.playable_cards(player):
            return "You can't play that card"
        if card.colour is None and colour not in COLOURS:
            return "Pick a colour for your wild"
        player.hand.remove(card)
        self.pile.append(card)
        self.colour = colour if card.colour is None else card.colour  # type: ignore[assignment]
        self.log.append(f"{player.name} plays {card}" + (f", colour is now {COLOURS[self.colour]}" if card.colour is None else ""))
        if not player.hand:
            self.winner = player
            self.log.append(f":trophy: {player.name} is out of cards and wins!")
            self.actions += 1
            return None

        steps = 1
        if card.value == REVERSE:
            self.direction *= -1
            steps = 2 if len(self.players) == 2 else 1  # reverse is a skip with two players
        elif card.value == SKIP:
            steps = 2
        elif card.value in (DRAW2, WILD4):
            victim = self.players[self._next()]
            self._draw(victim, 2 if card.value == DRAW2 else 4)
            self.log.append(f"{victim.name} draws {2 if card.value == DRAW2 else 4} and is skipped")
            steps = 2
        self._end_turn(steps)
        return None

    def draw(self, user_id: int) -> str | None:
        player = self.player(user_id)
        if player is None or player is not self.current or self.winner:
            return "It's not your turn"
        if self.drew:
            return "You already drew, play that card or pass"
        card = self._draw(player, 1)
        self.log.append(f"{player.name} draws a card")
        self.drew = True
        self.actions += 1
        if not card or not self.playable(card[0]):
            self._end_turn()
        return None

    def pass_turn(self, user_id: int) -> str | None:
        if (player := self.player(user_id)) is None or player is not self.current or not self.drew:
            return "You can only pass after drawing"
        self.log.append(f"{player.name} passes")
        self._end_turn()
        return None

    def call_last_card(self, user_id: int) -> str | None:
        player = self.player(user_id)
        if player is None or len(player.hand) > 2:
            return "You can only call it with 1 or 2 cards left"
        self.called.add(user_id)
        self.log.append(f":mega: {player.name} calls last card!")
        return None

    def catch(self, user_id: int) -> str | None:
        # anyone sitting on 1 card without calling it draws 2
        catcher = self.player(user_id)
        if catcher is None:
            return "You aren't in this game"
        caught = [p for p in self.players if len(p.hand) == 1 and p.id not in self.called and p.id != user_id]
        if not caught or self.winner:
            return "Nobody to catch"
        for p in caught:
            self._draw(p, CATCH_PENALTY)
            self.log.append(f":rotating_light: {catcher.name} caught {p.name}, who draws {CATCH_PENALTY}")
        return None

    def leave(self, user_id: int):
        player = self.player(user_id)
        if player is None:
            return
        index = self.players.index(player)
        was_turn = self.started and index == self.turn
        # their cards go back under the deck
        self.deck = player.hand + self.deck
        self.players.remove(player)
        self.called.discard(user_id)
        if not self.started:
            return
        self.log.append(f"{player.name} left the game")
        if len(self.players) == 1:
            self.winner = self.players[0]
            self.log.append(f":trophy: {self.winner.name} wins, everyone else left!")
            return
        # keep pointing at the same player, or pass the turn on if it was the leaver's
        if index < self.turn or (was_turn and self.direction == -1):
            self.turn -= 1
        self.turn %= len(self.players)
        if was_turn:
            self.drew = False
        self.actions += 1
