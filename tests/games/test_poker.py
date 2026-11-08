import random

from utils.games.poker import Poker, Seat, score5, best_hand, HAND_NAMES
from utils.games.poker import hand_name, show


class RiggedShuffle:
    # shuffle() puts these cards on top of the deck (dealt with pop, so last = first dealt)
    def __init__(self, *first_cards: str):
        self.first = list(first_cards)

    def shuffle(self, deck: list[str]):
        rest = [c for c in deck if c not in self.first]
        deck[:] = rest + list(reversed(self.first))


def hand(*cards: str) -> tuple[str, ...]:
    return cards


def test_hand_ranking():
    order = [
        hand("2♠", "7♥", "9♦", "J♣", "K♠"),  # high card
        hand("2♠", "2♥", "9♦", "J♣", "K♠"),  # pair
        hand("2♠", "2♥", "9♦", "9♣", "K♠"),  # two pair
        hand("2♠", "2♥", "2♦", "J♣", "K♠"),  # trips
        hand("A♠", "2♥", "3♦", "4♣", "5♠"),  # wheel straight
        hand("6♠", "7♥", "8♦", "9♣", "T♠"),  # straight
        hand("2♠", "7♠", "9♠", "J♠", "K♠"),  # flush
        hand("2♠", "2♥", "2♦", "K♣", "K♠"),  # full house
        hand("2♠", "2♥", "2♦", "2♣", "K♠"),  # quads
        hand("9♠", "T♠", "J♠", "Q♠", "K♠"),  # straight flush
    ]
    scores = [score5(h) for h in order]
    assert scores == sorted(scores) and len(set(scores)) == len(scores)
    # kickers decide equal pairs
    assert score5(hand("A♠", "A♥", "K♦", "4♣", "2♠")) > score5(hand("A♦", "A♣", "Q♦", "J♣", "T♠"))
    assert HAND_NAMES[best_hand(["A♠", "A♥", "A♦", "K♣", "K♠", "2♥", "3♦"])[0]] == "Full house"


def deal(stacks: list[int], *cards: str, sb: int = 5) -> Poker:
    game = Poker(sb, rng=RiggedShuffle(*cards))
    for i, stack in enumerate(stacks):
        game.seats.append(Seat(i, f"p{i}", stack))
    game.start_hand()
    return game


def test_blinds_and_preflop_order():
    # 3 players: dealer is seat 0, sb seat 1, bb seat 2, seat 0 acts first
    game = deal([1000, 1000, 1000])
    assert (game.seats[1].bet, game.seats[2].bet) == (5, 10)
    assert game.turn().id == 0
    assert game.act(0, "call") is None and game.turn().id == 1
    assert game.act(1, "call") is None and game.turn().id == 2
    assert game.act(2, "check") is None  # big blind closes preflop
    assert game.street == "flop" and len(game.board) == 3 and game.turn().id == 1  # first after dealer


def test_heads_up_dealer_is_small_blind():
    game = deal([1000, 1000])
    assert game.seats[0].bet == 5 and game.seats[1].bet == 10 and game.turn().id == 0
    game.act(0, "call")
    game.act(1, "check")
    assert game.turn().id == 1  # big blind acts first after the flop


def test_raise_rules_and_fold_win():
    game = deal([1000, 1000, 1000])
    assert game.act(0, "raise", 15) == "The minimum raise is to 20"
    assert game.act(0, "raise", 40) is None and game.min_raise_to() == 70
    assert game.act(1, "fold") is None
    assert game.act(2, "fold") is None
    assert not game.running and game.seats[0].stack == 1000 + 15  # won the blinds
    assert sum(s.stack for s in game.seats) == 3000


def test_all_in_side_pot_and_run_out():
    # p0 has 100 and the best hand, p1/p2 have more and fight over the side pot
    cards = ["A♠", "A♥",   # p0
             "K♠", "K♥",   # p1
             "2♣", "7♦",   # p2
             "3♠", "8♥", "9♣", "J♦", "4♣"]  # board
    # start_hand deals two cards per player in seat order, then the board
    game = Poker(5, rng=RiggedShuffle(*cards))
    game.seats = [Seat(0, "p0", 100), Seat(1, "p1", 500), Seat(2, "p2", 500)]
    game.start_hand()
    assert game.act(0, "all_in") is None
    assert game.act(1, "raise", 300) is None
    assert game.act(2, "call") is None
    # p1 and p2 still act on later streets
    while game.running:
        game.act(game.turn().id, "check")
    stacks = {s.id: s.stack for s in game.seats}
    assert stacks[0] == 300  # main pot: 100 from each
    assert stacks[1] == 200 + 400  # kings win the side pot of 200 + 200
    assert stacks[2] == 200
    assert sum(stacks.values()) == 1100


def test_everyone_all_in_runs_the_board_out():
    game = deal([50, 50])
    game.act(0, "all_in")
    game.act(1, "call")
    assert not game.running and len(game.board) == 5 and sum(s.stack for s in game.seats) == 100


def test_chips_are_never_created():
    rng = random.Random(0)
    for _ in range(300):
        game = Poker(5, rng=rng)
        game.seats = [Seat(i, f"p{i}", rng.randint(20, 400)) for i in range(rng.randint(2, 6))]
        total = sum(s.stack for s in game.seats)
        game.start_hand()
        while game.running:
            seat = game.turn()
            action = rng.choice(sorted(game.legal(seat)))
            game.act(seat.id, action, game.min_raise_to() if action == "raise" else 0)
        assert sum(s.stack for s in game.seats) == total


def test_leaving_folds_you():
    game = deal([1000, 1000, 1000])
    game.leave(2)  # not their turn
    assert game.seats[2].folded and game.seats[2].leaving
    game.act(0, "fold")
    assert not game.running and game.seats[1].stack == 1000 + 10  # wins both blinds back


def test_removing_a_seat_keeps_the_button():
    game = deal([1000, 1000, 1000, 1000])
    game.dealer = 2
    game.remove(game.seats[0])
    assert game.seats[game.dealer].id == 2


def test_show_and_hand_name():
    assert show("T♠") == "10♠" and show("A♥") == "A♥"
    assert hand_name([]) == "" and hand_name(["A♠", "A♥", "K♦", "Q♣"]) == ""  # under 5 cards
    assert hand_name(["A♠", "A♥", "K♦", "Q♣", "2♠"]) == "Pair"
    assert hand_name(["T♠", "J♠", "Q♠", "K♠", "A♠", "2♥", "2♦"]) == "Straight flush"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
