import random

from utils.games.blackjack import Hand, Round, hand_value, payout, can_split, split, dealer_play, MAX_HANDS
from utils.games.blackjack import card_value, is_blackjack


class Deck:
    # a rigged rng: draw() takes rank then suit, so feed it cards in order
    def __init__(self, *cards: str):
        self.picks = [part for card in cards for part in (card[:-1], card[-1])]

    def choice(self, options):
        return self.picks.pop(0) if self.picks else options[0]


def test_hand_values():
    assert hand_value(["A♠", "K♥"]) == 21
    assert hand_value(["A♠", "A♥", "9♦"]) == 21
    assert hand_value(["K♠", "Q♥", "5♦"]) == 25


def test_payouts():
    assert payout(Hand(["A♠", "K♥"], 100), ["9♠", "9♥"]) == 250  # natural pays 3:2
    assert payout(Hand(["A♠", "K♥"], 100, from_split=True), ["9♠", "9♥"]) == 200  # split 21 is 1:1
    assert payout(Hand(["A♠", "K♥"], 100), ["A♦", "Q♣"]) == 100  # both naturals push
    assert payout(Hand(["10♠", "Q♥"], 100), ["A♦", "Q♣"]) == 0  # dealer natural
    assert payout(Hand(["10♠", "7♥"], 100), ["10♦", "6♣", "9♠"]) == 200  # dealer bust
    assert payout(Hand(["10♠", "7♥"], 100), ["10♦", "7♣"]) == 100  # push
    assert payout(Hand(["10♠", "8♥", "5♦"], 100), ["10♦", "6♣", "9♠"]) == 0  # player bust loses first


def test_split():
    hands = [Hand(["8♠", "8♥"], 50)]
    assert can_split(hands, hands[0])
    assert can_split([Hand(["K♠", "10♥"], 50)], Hand(["K♠", "10♥"], 50))  # same value counts
    assert not can_split([Hand(["8♠", "9♥"], 50)], Hand(["8♠", "9♥"], 50))
    assert not can_split([Hand(["8♠", "8♥"], 50)] * MAX_HANDS, Hand(["8♠", "8♥"], 50))
    first, second = split(Hand(["A♠", "A♥"], 50), Deck("K♦", "9♣"))
    assert first.cards == ["A♠", "K♦"] and second.cards == ["A♥", "9♣"]
    assert first.done and second.done and first.from_split  # split aces get one card


def test_round_with_split_plays_each_hand():
    # player 8 8, dealer 10 7, split draws 3 and 10, then hit 10 on the first hand
    round_ = Round(100, rng=Deck("8♠", "8♥", "10♦", "7♣", "3♠", "10♥", "10♣"))
    assert round_.can_split
    round_.split()
    assert len(round_.hands) == 2 and round_.active == 0
    round_.hit()  # 8 3 10 = 21, moves on by itself
    assert round_.active == 1 and round_.hands[0].value == 21
    round_.stand()  # 8 10 = 18
    assert round_.over
    assert round_.finish() == 200 + 200  # both beat the dealer's 17


def test_dealer_draws_to_17():
    assert hand_value(dealer_play(["10♠", "6♥"], Deck("5♦"))) == 21
    assert dealer_play(["10♠", "7♥"], random.Random(0)) == ["10♠", "7♥"]


def test_surrender_and_double():
    round_ = Round(100, rng=Deck("10♠", "6♥", "10♦", "7♣"))
    assert round_.can_surrender
    round_.surrendered = True
    assert round_.over and round_.finish() == 50

    round_ = Round(100, rng=Deck("5♠", "6♥", "10♦", "7♣", "10♥"))
    round_.double()
    assert round_.over and round_.hands[0].bet == 200 and round_.finish() == 400  # 21 beats 17, 1:1 on 200


def test_card_value_and_blackjack():
    assert [card_value(c) for c in ("A♠", "2♥", "10♦", "J♣", "Q♠", "K♥")] == [11, 2, 10, 10, 10, 10]
    assert is_blackjack(["A♠", "K♥"]) and is_blackjack(["10♦", "A♣"])
    assert not is_blackjack(["7♠", "7♥", "7♦"])  # 21 but three cards
    assert not is_blackjack(["A♠", "9♥"]) and not is_blackjack([])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
