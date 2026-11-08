from .cards import Card, PokerHand, Enhancement
from .deck import Deck
from .joker_types import Joker, JokerCard

def _check_full_house(cards: Deck, smeared_joker: bool) -> bool:
    return cards.check_case_rank([3, 2]) and not cards.check_matching_suit(5, smeared_joker)


def _check_flush_house(cards: Deck, smeared_joker: bool) -> bool:
    return cards.check_case_rank([3, 2]) and cards.check_matching_suit(5, smeared_joker)


def _check_flush_five(cards: Deck, smeared_joker: bool) -> bool:
    return cards.check_case_rank([5]) and cards.check_matching_suit(5, smeared_joker)


def _check_straight_flush(cards: Deck, smeared_joker: bool, four_fingers: bool, shortcut: bool) -> bool:
    if cards.check_matching_suit(5, smeared_joker) and cards.check_consecutive_rank(shortcut):
        return True
    if four_fingers and cards.check_matching_suit(4, smeared_joker) and cards.check_consecutive_rank_4(shortcut):
        return True
    return False


def _check_flush(cards: Deck, smeared_joker: bool, four_fingers: bool) -> bool:
    return cards.check_matching_suit(5, smeared_joker) or (four_fingers and cards.check_matching_suit(4, smeared_joker))


def _check_five_of_a_kind(cards: Deck) -> bool:
    return cards.check_case_rank([5])


def _check_four_of_a_kind(cards: Deck) -> bool:
    return cards.check_case_rank([4])


def _check_three_of_a_kind(cards: Deck) -> bool:
    return cards.check_case_rank([3])


def _check_two_pair(cards: Deck) -> bool:
    return cards.check_case_rank([2, 2])


def _check_straight(cards: Deck, four_fingers: bool, shortcut: bool) -> bool:
    if len(cards) >= 5 and cards.check_consecutive_rank(shortcut):
        return True
    if four_fingers and cards.check_consecutive_rank_4(shortcut):
        return True
    return False


def _check_pair(cards: Deck) -> bool:
    return cards.check_case_rank([2])


def _joker_flags(jokers: list[JokerCard]) -> tuple[bool, bool, bool]:
    four_fingers = any(j.joker == Joker.FOUR_FINGERS for j in jokers)
    smeared = any(j.joker == Joker.SMEARED_JOKER for j in jokers)
    shortcut = any(j.joker == Joker.SHORTCUT for j in jokers)
    return four_fingers, smeared, shortcut


def calculate_base_score(cards: Deck, jokers: list[JokerCard]) -> tuple[PokerHand, float, float]:
    four_fingers, smeared, shortcut = _joker_flags(jokers)

    if _check_full_house(cards, smeared):
        return PokerHand.FULL_HOUSE, 40.0, 4.0
    if _check_flush_house(cards, smeared):
        return PokerHand.FLUSH_HOUSE, 140.0, 14.0
    if _check_flush_five(cards, smeared):
        return PokerHand.FLUSH_FIVE, 160.0, 16.0
    if _check_straight_flush(cards, smeared, four_fingers, shortcut):
        return PokerHand.STRAIGHT_FLUSH, 100.0, 8.0
    if _check_five_of_a_kind(cards):
        return PokerHand.FIVE_OF_A_KIND, 120.0, 12.0
    if _check_four_of_a_kind(cards):
        return PokerHand.FOUR_OF_A_KIND, 60.0, 7.0
    if _check_flush(cards, smeared, four_fingers):
        return PokerHand.FLUSH, 35.0, 4.0
    if _check_three_of_a_kind(cards):
        return PokerHand.THREE_OF_A_KIND, 30.0, 3.0
    if _check_two_pair(cards):
        return PokerHand.TWO_PAIR, 20.0, 2.0
    if _check_straight(cards, four_fingers, shortcut):
        return PokerHand.STRAIGHT, 30.0, 4.0
    if _check_pair(cards):
        return PokerHand.PAIR, 10.0, 2.0
    return PokerHand.HIGH_CARD, 5.0, 1.0


def check_card_is_counted(poker_hand: PokerHand, card: Card, cards: Deck,
                          jokers: list[JokerCard]) -> bool:
    rank = card.rank

    if any(j.joker == Joker.FOUR_FINGERS for j in jokers):
        shortcut = any(j.joker == Joker.SHORTCUT for j in jokers)
        smeared = any(j.joker == Joker.SMEARED_JOKER for j in jokers)
        # with 4 card hands only the cards making the flush or straight score
        in_flush = card.enhancement == Enhancement.WILD or cards.get_matching_suit_count(card.suit, smeared) >= 4
        if poker_hand == PokerHand.STRAIGHT_FLUSH:
            return in_flush or cards.check_card_matches_consecutive_rank_4(card, shortcut)
        if poker_hand == PokerHand.STRAIGHT:
            return cards.check_card_matches_consecutive_rank_4(card, shortcut)
        if poker_hand == PokerHand.FLUSH:
            return in_flush

    if poker_hand in (PokerHand.PAIR, PokerHand.TWO_PAIR):
        return cards.check_card_matches_rank(rank, 2)
    if poker_hand == PokerHand.THREE_OF_A_KIND:
        return cards.check_card_matches_rank(rank, 3)
    if poker_hand == PokerHand.FOUR_OF_A_KIND:
        return cards.check_card_matches_rank(rank, 4)
    if poker_hand in (PokerHand.STRAIGHT, PokerHand.FLUSH, PokerHand.FULL_HOUSE):
        return True
    if poker_hand in (PokerHand.STRAIGHT_FLUSH, PokerHand.FIVE_OF_A_KIND,
                      PokerHand.FLUSH_HOUSE, PokerHand.FLUSH_FIVE):
        return True
    if poker_hand == PokerHand.HIGH_CARD:
        return cards.check_highest_rank(card)
    return False
