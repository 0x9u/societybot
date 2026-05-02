from __future__ import annotations

from typing import Dict, List, Optional

from .cards import Card, Edition, Enhancement, Rank, Suit, SuitColor
from .cardscore import CardScore
from .deck import Deck
from .joker_types import Joker, JokerCard
from .round import Round

_BLUEPRINT_NON_COPYABLE = {
    Joker.FOUR_FINGERS, Joker.SHORTCUT, Joker.PAREIDOLIA,
    Joker.SPLASH, Joker.SMEARED_JOKER,
}


def _get_joker_attribute(joker_card: JokerCard, blueprint_attribute: Optional[Joker]) -> Joker:
    return blueprint_attribute if blueprint_attribute is not None else joker_card.joker


def _check_if_lowest_rank(card: Card, cards: List[Card]) -> bool:
    if not cards:
        return False
    min_order = min(c.rank.order for c in cards)
    for c in reversed(cards):
        if c.rank.order == min_order:
            return c == card
    return False


def check_joker_independent(joker_card: JokerCard, blueprint_attribute: Optional[Joker],
                            counted_cards: Deck, round_obj: Round, score: CardScore) -> None:
    if joker_card.edition == Edition.FOIL:
        score.add_chips_joker_name(50.0, joker_card.joker, "Foil")
    elif joker_card.edition == Edition.HOLOGRAPHIC:
        score.add_mult_joker_name(10.0, joker_card.joker, "Holographic")

    joker = _get_joker_attribute(joker_card, blueprint_attribute)
    played = Deck(round_obj.cards_played)

    match joker:
        case Joker.JOKER:
            score.add_mult_joker(4.0, Joker.JOKER, None)
        case Joker.JOLLY_JOKER:
            if _contains_pair(played):
                score.add_mult_joker(8.0, Joker.JOLLY_JOKER, None)
        case Joker.ZANY_JOKER:
            if _contains_three_of_a_kind(played):
                score.add_mult_joker(12.0, Joker.ZANY_JOKER, None)
        case Joker.MAD_JOKER:
            if _contains_two_pair(played):
                score.add_mult_joker(10.0, Joker.MAD_JOKER, None)
        case Joker.CRAZY_JOKER:
            if _contains_straight(played, round_obj.jokers):
                score.add_mult_joker(12.0, Joker.CRAZY_JOKER, None)
        case Joker.DROLL_JOKER:
            if _contains_flush(played, round_obj.jokers):
                score.add_mult_joker(10.0, Joker.DROLL_JOKER, None)
        case Joker.SLY_JOKER:
            if _contains_pair(played):
                score.add_chips_joker(50.0, Joker.SLY_JOKER, None)
        case Joker.WILY_JOKER:
            if _contains_three_of_a_kind(played):
                score.add_chips_joker(100.0, Joker.WILY_JOKER, None)
        case Joker.CLEVER_JOKER:
            if _contains_two_pair(played):
                score.add_chips_joker(80.0, Joker.CLEVER_JOKER, None)
        case Joker.DEVIOUS_JOKER:
            if _contains_straight(played, round_obj.jokers):
                score.add_chips_joker(100.0, Joker.DEVIOUS_JOKER, None)
        case Joker.CRAFTY_JOKER:
            if _contains_flush(played, round_obj.jokers):
                score.add_chips_joker(80.0, Joker.CRAFTY_JOKER, None)
        case Joker.ABSTRACT_JOKER:
            score.add_mult_joker(3.0 * len(round_obj.jokers), Joker.ABSTRACT_JOKER, None)
        case Joker.BLACKBOARD:
            held = round_obj.cards_held_in_hand
            if all(c.suit.color == SuitColor.BLACK or c.enhancement == Enhancement.WILD for c in held):
                score.multiply_mult_joker(3.0, Joker.BLACKBOARD, None)
        case Joker.FLOWER_POT:
            smeared = any(j.joker == Joker.SMEARED_JOKER for j in round_obj.jokers)
            # without smeared, we need >=1 of each suit; otherwise, need 2 of each color.
            all_suits = (
                counted_cards.get_matching_suit_count(Suit.DIAMONDS, smeared) >= 1
                and counted_cards.get_matching_suit_count(Suit.CLUBS, smeared) >= 1
                and counted_cards.get_matching_suit_count(Suit.HEARTS, smeared) >= 1
                and counted_cards.get_matching_suit_count(Suit.SPADES, smeared) >= 1
            )
            if (not smeared and all_suits) or (
                smeared
                and counted_cards.get_matching_suit_count(Suit.DIAMONDS, smeared) >= 2
                and counted_cards.get_matching_suit_count(Suit.CLUBS, smeared) >= 2
            ):
                score.multiply_mult_joker(3.0, Joker.FLOWER_POT, None)

    if joker_card.edition == Edition.POLYCHROME:
        score.multiply_mult_joker_name(1.5, joker, "Polychrome")


def check_joker_on_held(card: Card, joker_attributes: Dict[int, Joker],
                        round_obj: Round, score: CardScore) -> None:
    for i, joker_card in enumerate(round_obj.jokers):
        joker = _get_joker_attribute(joker_card, joker_attributes.get(i))

        match joker:
            case Joker.RAISED_FIST:
                if _check_if_lowest_rank(card, round_obj.cards_held_in_hand):
                    score.add_mult_joker(2.0 * card.rank.rank_value, Joker.RAISED_FIST, card)
            case Joker.BARON:
                if card.rank == Rank.KING:
                    score.multiply_mult_joker(1.5, Joker.BARON, card)


def check_joker_on_scored(joker_card: JokerCard, blueprint_attribute: Optional[Joker],
                          card: Card, jokers: List[JokerCard],
                          score: CardScore, first_face: bool) -> None:
    joker = _get_joker_attribute(joker_card, blueprint_attribute)
    smeared = any(j.joker == Joker.SMEARED_JOKER for j in jokers)
    contains_pareidolia = any(j.joker == Joker.PAREIDOLIA for j in jokers)

    match joker:
        case Joker.GREEDY_JOKER:
            if card.suit == Suit.DIAMONDS or card.enhancement == Enhancement.WILD or (smeared and card.suit.color == SuitColor.RED):
                score.add_mult_joker(3.0, Joker.GREEDY_JOKER, card)
        case Joker.LUSTY_JOKER:
            if card.suit == Suit.HEARTS or card.enhancement == Enhancement.WILD or (smeared and card.suit.color == SuitColor.RED):
                score.add_mult_joker(3.0, Joker.LUSTY_JOKER, card)
        case Joker.WRATHFUL_JOKER:
            if card.suit == Suit.SPADES or card.enhancement == Enhancement.WILD or (smeared and card.suit.color == SuitColor.BLACK):
                score.add_mult_joker(3.0, Joker.WRATHFUL_JOKER, card)
        case Joker.GLUTTONOUS_JOKER:
            if card.suit == Suit.CLUBS or card.enhancement == Enhancement.WILD or (smeared and card.suit.color == SuitColor.BLACK):
                score.add_mult_joker(3.0, Joker.GLUTTONOUS_JOKER, card)
        case Joker.FIBONACCI:
            if card.rank in (Rank.ACE, Rank.TWO, Rank.THREE, Rank.FIVE, Rank.EIGHT):
                score.add_mult_joker(8.0, Joker.FIBONACCI, card)
        case Joker.SCARY_FACE:
            if card.rank.is_face or contains_pareidolia:
                score.add_chips_joker(30.0, Joker.SCARY_FACE, card)
        case Joker.EVEN_STEVEN:
            if card.rank.rank_value % 2.0 == 0.0 and not card.rank.is_face:
                score.add_mult_joker(4.0, Joker.EVEN_STEVEN, card)
        case Joker.ODD_TODD:
            if card.rank.rank_value % 2.0 != 0.0:
                score.add_chips_joker(31.0, Joker.ODD_TODD, card)
        case Joker.PHOTOGRAPH:
            if first_face and (card.rank.is_face or contains_pareidolia):
                score.multiply_mult_joker(2.0, Joker.PHOTOGRAPH, card)
        case Joker.SMILEY_FACE:
            if card.rank.is_face or contains_pareidolia:
                score.add_mult_joker(5.0, Joker.SMILEY_FACE, card)


def joker_pre_game(jokers: List[JokerCard]) -> Dict[int, Joker]:
    joker_attributes: Dict[int, Joker] = {}
    for i, j in enumerate(jokers):
        if j.joker == Joker.BLUEPRINT:
            # placeholder, will be resolved below
            joker_attributes[i] = j.joker

    safety = 0
    while any(v == Joker.BLUEPRINT for v in joker_attributes.values()):
        safety += 1
        if safety > 1000:
            break
        for i in list(joker_attributes.keys()):
            if joker_attributes.get(i) != Joker.BLUEPRINT:
                continue

            if i + 1 >= len(jokers):
                joker_attributes.pop(i, None)
                continue

            next_card = jokers[i + 1].joker
            if next_card == Joker.BLUEPRINT:
                next_resolved = joker_attributes.get(i + 1)
                if next_resolved is None:
                    joker_attributes.pop(i, None)
                    continue
                next_card = next_resolved

            if next_card in _BLUEPRINT_NON_COPYABLE:
                joker_attributes.pop(i, None)
                continue

            joker_attributes[i] = next_card

    return joker_attributes


def _contains_pair(cards: Deck) -> bool:
    return cards.check_case_rank([2])


def _contains_three_of_a_kind(cards: Deck) -> bool:
    return cards.check_case_rank([3])


def _contains_two_pair(cards: Deck) -> bool:
    return cards.check_case_rank([2, 2])


def _contains_straight(cards: Deck, jokers: List[JokerCard]) -> bool:
    four_fingers = any(j.joker == Joker.FOUR_FINGERS for j in jokers)
    shortcut = any(j.joker == Joker.SHORTCUT for j in jokers)
    if len(cards) >= 5 and cards.check_consecutive_rank(shortcut):
        return True
    if four_fingers and cards.check_consecutive_rank_4(shortcut):
        return True
    return False


def _contains_flush(cards: Deck, jokers: List[JokerCard]) -> bool:
    four_fingers = any(j.joker == Joker.FOUR_FINGERS for j in jokers)
    smeared = any(j.joker == Joker.SMEARED_JOKER for j in jokers)
    return cards.check_matching_suit(5, smeared) or (four_fingers and cards.check_matching_suit(4, smeared))
