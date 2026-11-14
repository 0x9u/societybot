from .cards import Card, Edition, Enhancement, PokerHand
from .cardscore import CardScore
from .deck import Deck
from .joker_types import Joker, JokerCard
from .jokers import (
    check_joker_independent,
    check_joker_on_held,
    check_joker_on_scored,
    joker_pre_game,
)
from .pokerhand import calculate_base_score, check_card_is_counted
from .round import Round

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


def _check_card_enhancements(card: Card, score: CardScore) -> None:
    if not card.enhancement:
        return
    e = card.enhancement
    if e == Enhancement.BONUS:
        score.add_chips_name(30.0, card, "Bonus")
    elif e == Enhancement.MULT:
        score.add_mult_name(4.0, card, "Mult")
    elif e == Enhancement.GLASS:
        score.multiply_mult_name(2.0, card, "Glass")
    # steel and wild handled elsewhere


def _check_card_editions(card: Card, score: CardScore) -> None:
    if not card.edition:
        return
    e = card.edition
    if e == Edition.FOIL:
        score.add_chips_name(50.0, card, "Foil")
    elif e == Edition.HOLOGRAPHIC:
        score.add_mult_name(10.0, card, "Holographic")
    elif e == Edition.POLYCHROME:
        score.multiply_mult_name(1.5, card, "Polychrome")


def _score_card(card: Card, jokers: list[JokerCard],
                joker_attributes: dict[int, Joker],
                first_face: bool, score: CardScore) -> None:
    score.add_chips(card.rank.rank_value, card)
    _check_card_enhancements(card, score)
    _check_card_editions(card, score)
    for i, joker in enumerate(jokers):
        check_joker_on_scored(joker, joker_attributes.get(i), card, jokers, score, first_face)


def get_score(round_obj: Round) -> tuple[float, float, list[str], PokerHand]:
    played = Deck(round_obj.cards_played)
    in_hand = Deck(round_obj.cards_held_in_hand)
    jokers = round_obj.jokers

    joker_attributes = joker_pre_game(jokers)

    poker_hand, base_chips, base_mult = calculate_base_score(played, jokers)
    level = round_obj.planet_levels.get(poker_hand, 1)
    if level > 1:
        # NOTE: levels raise the base, so joker xmult multiplies them too
        extra_chips, extra_mult = PLANET_LEVEL_BONUS[poker_hand]
        base_chips += extra_chips * (level - 1)
        base_mult += extra_mult * (level - 1)

    score = CardScore(chips=base_chips, mult=base_mult)
    has_splash = any(j.joker == Joker.SPLASH for j in jokers)
    score.log.append(f"{poker_hand.value}{f' Lv {level}' if level > 1 else ''} ({base_chips:g} x {base_mult:g})")

    counted_cards_list = [
        c for c in played
        if check_card_is_counted(poker_hand, c, played, jokers) or has_splash
    ]
    counted_cards = Deck(counted_cards_list)

    has_pareidolia = any(j.joker == Joker.PAREIDOLIA for j in jokers)
    seen_face = False
    sock_buskin_count = sum(
        1 for i, j in enumerate(jokers)
        if j.joker == Joker.SOCK_AND_BUSKIN or joker_attributes.get(i) == Joker.SOCK_AND_BUSKIN
    )

    for card in counted_cards:
        first_face = (not seen_face) and (card.rank.is_face or has_pareidolia)
        if card.rank.is_face or has_pareidolia:
            seen_face = True

        _score_card(card, jokers, joker_attributes, first_face, score)
        if card.rank.is_face or has_pareidolia:
            for _ in range(sock_buskin_count):
                score.log.append(f"Retrigger {card.short()} Sock and Buskin")
                _score_card(card, jokers, joker_attributes, first_face, score)

    # hand in hand effects
    mime_count = sum(
        1 for i, j in enumerate(jokers)
        if j.joker == Joker.MIME or joker_attributes.get(i) == Joker.MIME
    )

    for card in in_hand:
        if card.enhancement == Enhancement.STEEL:
            score.multiply_mult_steel(card)
        check_joker_on_held(card, joker_attributes, round_obj, score)

        for _ in range(mime_count):
            if card.enhancement == Enhancement.STEEL:
                score.log.append(f"Retrigger {card.short()} Mime")
                score.multiply_mult_steel(card)
            check_joker_on_held(card, joker_attributes, round_obj, score)

    # independent joker effects
    for i, joker in enumerate(jokers):
        check_joker_independent(
            joker, joker_attributes.get(i), counted_cards, round_obj, score
        )

    return score.chips, score.mult, score.log, poker_hand
