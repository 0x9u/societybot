import random

from cogs.games.balatro import parse_card_indexes, parse_joker_index
from utils.games.balatro import (
    BlindKind, Card, CardRenderer, DeckType, Edition, Enhancement, GameState,
    Joker, JokerCard, PokerHand, Rank, Round, ShopItem, ShopItemKind, Suit,
    blind_target, get_score,
)
from utils.games.balatro.deck import Deck
from utils.games.balatro.pokerhand import calculate_base_score, check_card_is_counted
from utils.games.balatro.jokers import joker_pre_game

_RANKS = {r.value: r for r in Rank}
_SUITS = {"S": Suit.SPADES, "H": Suit.HEARTS, "D": Suit.DIAMONDS, "C": Suit.CLUBS}


def cards(s: str) -> list[Card]:
    # "AS 10H KD" -> cards
    return [Card(_RANKS[t[:-1]], _SUITS[t[-1]]) for t in s.split()]


def jk(*names: Joker) -> list[JokerCard]:
    return [JokerCard(j) for j in names]


def hand(s: str, *jokers: Joker) -> PokerHand:
    return calculate_base_score(Deck(cards(s)), jk(*jokers))[0]


def score(played: str, held: str = "", *jokers: Joker) -> tuple[float, float]:
    chips, mult, _ = get_score(Round(cards(played), cards(held), jk(*jokers)))
    return chips, mult


# poker hand detection

def test_high_card():
    assert calculate_base_score(Deck(cards("2S 5H 9D JC KS")), []) == (PokerHand.HIGH_CARD, 5.0, 1.0)


def test_pair():
    assert calculate_base_score(Deck(cards("KS KH 2D 5C 9S")), []) == (PokerHand.PAIR, 10.0, 2.0)


def test_two_pair():
    assert calculate_base_score(Deck(cards("KS KH 2D 2C 9S")), []) == (PokerHand.TWO_PAIR, 20.0, 2.0)


def test_three_of_a_kind():
    assert calculate_base_score(Deck(cards("KS KH KD 2C 9S")), []) == (PokerHand.THREE_OF_A_KIND, 30.0, 3.0)


def test_straight():
    assert calculate_base_score(Deck(cards("5S 6H 7D 8C 9S")), []) == (PokerHand.STRAIGHT, 30.0, 4.0)


def test_straight_ace_high_and_ace_low():
    assert hand("10S JH QD KC AS") == PokerHand.STRAIGHT
    assert hand("AS 2H 3D 4C 5S") == PokerHand.STRAIGHT


def test_straight_no_wraparound():
    assert hand("QS KH AD 2C 3S") == PokerHand.HIGH_CARD


def test_four_card_straight_needs_four_fingers():
    assert hand("5S 6H 7D 8C") == PokerHand.HIGH_CARD
    assert hand("5S 6H 7D 8C", Joker.FOUR_FINGERS) == PokerHand.STRAIGHT
    assert hand("5S 6H 7D 8C KS", Joker.FOUR_FINGERS) == PokerHand.STRAIGHT


def test_shortcut_allows_one_gap():
    assert hand("2S 4H 6D 8C 10S") == PokerHand.HIGH_CARD
    assert hand("2S 4H 6D 8C 10S", Joker.SHORTCUT) == PokerHand.STRAIGHT


def test_flush():
    assert calculate_base_score(Deck(cards("2H 5H 9H JH KH")), []) == (PokerHand.FLUSH, 35.0, 4.0)


def test_four_card_flush_needs_four_fingers():
    assert hand("2H 5H 9H JH KS") == PokerHand.HIGH_CARD
    assert hand("2H 5H 9H JH KS", Joker.FOUR_FINGERS) == PokerHand.FLUSH


def test_four_fingers_five_suited_straight_is_straight_flush():
    assert hand("5H 6H 7H 8H KH", Joker.FOUR_FINGERS) == PokerHand.STRAIGHT_FLUSH


def test_four_fingers_flush_skips_off_suit_card():
    # the off-suit king adds nothing, so both score the same
    assert score("2H 5H 9H JH KS", "", Joker.FOUR_FINGERS) == score("2H 5H 9H JH", "", Joker.FOUR_FINGERS)


def test_text_card_shows_enhancement_once():

    renderer = CardRenderer.__new__(CardRenderer)
    renderer._emojis = {}
    assert renderer.render_card(Card(Rank.ACE, Suit.SPADES, Enhancement.BONUS)) == f"`{Card(Rank.ACE, Suit.SPADES, Enhancement.BONUS)}`"


def test_smeared_joker_merges_colours():
    assert hand("2H 5D 9H JD KH") == PokerHand.HIGH_CARD
    assert hand("2H 5D 9H JD KH", Joker.SMEARED_JOKER) == PokerHand.FLUSH


def test_wild_card_counts_as_any_suit():
    played = cards("2H 5H 9H JH") + [Card(Rank.KING, Suit.SPADES, Enhancement.WILD)]
    assert calculate_base_score(Deck(played), [])[0] == PokerHand.FLUSH


def test_full_house_beats_two_pair():
    assert calculate_base_score(Deck(cards("KS KH KD 2C 2S")), []) == (PokerHand.FULL_HOUSE, 40.0, 4.0)


def test_four_of_a_kind():
    assert calculate_base_score(Deck(cards("KS KH KD KC 2S")), []) == (PokerHand.FOUR_OF_A_KIND, 60.0, 7.0)


def test_straight_flush_beats_flush_and_straight():
    assert calculate_base_score(Deck(cards("5H 6H 7H 8H 9H")), []) == (PokerHand.STRAIGHT_FLUSH, 100.0, 8.0)
    assert hand("AH 2H 3H 4H 5H") == PokerHand.STRAIGHT_FLUSH


def test_five_of_a_kind():
    assert calculate_base_score(Deck(cards("KS KH KD KC KS")), []) == (PokerHand.FIVE_OF_A_KIND, 120.0, 12.0)


def test_flush_house():
    assert calculate_base_score(Deck(cards("KH KH KH 2H 2H")), []) == (PokerHand.FLUSH_HOUSE, 140.0, 14.0)


def test_flush_five():
    assert calculate_base_score(Deck(cards("KH KH KH KH KH")), []) == (PokerHand.FLUSH_FIVE, 160.0, 16.0)


# counted cards

def test_pair_counts_only_paired_cards():
    played = Deck(cards("KS KH 2D 5C 9S"))
    counted = [c.short() for c in played if check_card_is_counted(PokerHand.PAIR, c, played, [])]
    assert counted == ["K♠", "K♥"]


def test_high_card_counts_only_highest():
    played = Deck(cards("2S 5H AD 9C"))
    counted = [c.short() for c in played if check_card_is_counted(PokerHand.HIGH_CARD, c, played, [])]
    assert counted == ["A♦"]


def test_four_fingers_straight_skips_extra_card():
    played = Deck(cards("5S 6H 7D 8C KS"))
    fingers = jk(Joker.FOUR_FINGERS)
    counted = [c.short() for c in played if check_card_is_counted(PokerHand.STRAIGHT, c, played, fingers)]
    assert counted == ["5♠", "6♥", "7♦", "8♣"]


# scoring

def test_score_high_card():
    # base 5x1 + ace 11 chips
    assert score("AS 2H 5D 9C JS") == (16.0, 1.0)


def test_score_pair_only_counts_pair_chips():
    # base 10x2 + 10 + 10 (kings), 9 not counted
    assert score("KS KH 9D") == (30.0, 2.0)


def test_score_enhancements_and_editions():
    played = [Card(Rank.TWO, Suit.SPADES, Enhancement.BONUS, Edition.FOIL)]
    chips, mult, _ = get_score(Round(played, [], []))
    assert (chips, mult) == (5 + 2 + 30 + 50, 1.0)
    played = [Card(Rank.TWO, Suit.SPADES, Enhancement.MULT, Edition.HOLOGRAPHIC)]
    chips, mult, _ = get_score(Round(played, [], []))
    assert (chips, mult) == (7.0, 1 + 4 + 10)
    played = [Card(Rank.TWO, Suit.SPADES, Enhancement.GLASS, Edition.POLYCHROME)]
    chips, mult, _ = get_score(Round(played, [], []))
    assert (chips, mult) == (7.0, 3.0)


def test_steel_held_card_multiplies():
    held = [Card(Rank.TWO, Suit.SPADES, Enhancement.STEEL)]
    chips, mult, _ = get_score(Round(cards("AS"), held, []))
    assert (chips, mult) == (16.0, 1.5)


def test_score_log_starts_with_hand_name():
    _, _, log = get_score(Round(cards("KS KH"), [], []))
    assert log[0] == "Pair (10 x 2)"


# jokers

def test_plain_joker_adds_four_mult():
    assert score("AS", "", Joker.JOKER) == (16.0, 5.0)


def test_jolly_and_sly_need_pair():
    assert score("KS KH", "", Joker.JOLLY_JOKER, Joker.SLY_JOKER) == (30.0 + 50, 2.0 + 8)
    assert score("KS QH", "", Joker.JOLLY_JOKER, Joker.SLY_JOKER) == (15.0, 1.0)


def test_suit_jokers():
    # greedy: +3 mult per scored diamond
    assert score("2D 2H", "", Joker.GREEDY_JOKER) == (14.0, 5.0)
    assert score("2D 2H", "", Joker.LUSTY_JOKER, Joker.SMEARED_JOKER) == (14.0, 8.0)


def test_fibonacci_and_odd_todd():
    assert score("AS", "", Joker.FIBONACCI) == (16.0, 9.0)
    assert score("AS", "", Joker.ODD_TODD) == (16.0 + 31, 1.0)
    assert score("KS", "", Joker.ODD_TODD) == (15.0, 1.0)


def test_even_steven_skips_faces():
    assert score("10S", "", Joker.EVEN_STEVEN) == (15.0, 5.0)
    assert score("KS", "", Joker.EVEN_STEVEN) == (15.0, 1.0)


def test_photograph_only_first_face():
    # pair of kings: x2 only on the first king
    assert score("KS KH", "", Joker.PHOTOGRAPH) == (30.0, 4.0)


def test_raised_fist_lowest_held():
    # lowest held is 3 -> +6 mult
    assert score("AS", "3H 9D", Joker.RAISED_FIST) == (16.0, 7.0)


def test_baron_held_kings():
    assert score("AS", "KH KD", Joker.BARON) == (16.0, 2.25)


def test_abstract_counts_jokers():
    assert score("AS", "", Joker.ABSTRACT_JOKER, Joker.SPLASH) == (16.0, 7.0)


def test_splash_counts_every_card():
    assert score("AS 2H", "", Joker.SPLASH) == (18.0, 1.0)


def test_sock_and_buskin_retriggers_faces():
    assert score("KS", "", Joker.SOCK_AND_BUSKIN) == (25.0, 1.0)


def test_mime_retriggers_held_steel():
    held = [Card(Rank.TWO, Suit.SPADES, Enhancement.STEEL)]
    chips, mult, _ = get_score(Round(cards("AS"), held, jk(Joker.MIME)))
    assert mult == 2.25


def test_blackboard_needs_all_black_held():
    assert score("AH", "2S 3C", Joker.BLACKBOARD) == (16.0, 3.0)
    assert score("AH", "2S 3H", Joker.BLACKBOARD) == (16.0, 1.0)


def test_joker_editions():
    jokers = [JokerCard(Joker.JOKER, Edition.FOIL), JokerCard(Joker.JOKER, Edition.POLYCHROME)]
    chips, mult, _ = get_score(Round(cards("AS"), [], jokers))
    assert (chips, mult) == (66.0, (1 + 4 + 4) * 1.5)


def test_blueprint_copies_right_neighbour():
    assert joker_pre_game(jk(Joker.BLUEPRINT, Joker.JOKER)) == {0: Joker.JOKER}
    assert joker_pre_game(jk(Joker.BLUEPRINT, Joker.BLUEPRINT, Joker.JOKER)) == {0: Joker.JOKER, 1: Joker.JOKER}
    assert joker_pre_game(jk(Joker.JOKER, Joker.BLUEPRINT)) == {}
    assert joker_pre_game(jk(Joker.BLUEPRINT, Joker.SPLASH)) == {}
    assert score("AS", "", Joker.BLUEPRINT, Joker.JOKER) == (16.0, 9.0)


# blinds

def test_blind_targets():
    assert [blind_target(1, k) for k in BlindKind] == [300, 450, 600]
    assert blind_target(8, BlindKind.BOSS) == 100000
    assert blind_target(20, BlindKind.SMALL) == 50000  # clamps past the table


# game state

def new_run(deck=DeckType.RED) -> GameState:
    random.seed(0)
    return GameState.new_run(1, deck)


def test_new_run_deck_configs():
    gs = new_run(DeckType.RED)
    assert len(gs.full_deck) == 52 and len(gs.hand) == 8 and len(gs.draw_pile) == 44
    assert (gs.money, gs.hands_left, gs.discards_left) == (4, 4, 4)
    gs = new_run(DeckType.BLACK)
    assert (gs.hands_left, gs.joker_slot_limit) == (3, 6)
    assert new_run(DeckType.YELLOW).money == 14


def test_toggle_select_limits():
    gs = new_run()
    assert not gs.toggle_select(-1) and not gs.toggle_select(8)
    assert all(gs.toggle_select(i) for i in range(5))
    assert not gs.toggle_select(5)
    assert gs.toggle_select(0) and gs.selected_indices == [1, 2, 3, 4]


def test_play_selected_scores_and_redraws():
    gs = new_run()
    gs.hand = cards("KS KH 2D 5C 9S 3H 4H 7C")
    gs.draw_pile = cards("AS AH")
    gs.selected_indices = [0, 1]
    chips, mult, total, _, played = gs.play_selected()
    assert (chips, mult, total, played) == (30.0, 2.0, 60.0, PokerHand.PAIR)
    assert gs.blind_score == 60 and gs.hands_left == 3 and len(gs.hand) == 8
    assert gs.selected_indices == []


def test_play_selected_applies_planet_level():
    gs = new_run()
    gs.hand = cards("KS KH 2D")
    gs.planet_levels[PokerHand.PAIR] = 3
    gs.selected_indices = [0, 1]
    chips, mult, *_ = gs.play_selected()
    assert (chips, mult) == (60.0, 4.0)


def test_play_and_discard_errors():
    gs = new_run()
    for fn in (gs.play_selected, gs.discard_selected):
        try:
            fn()
            assert False
        except ValueError:
            pass
    gs.selected_indices = [0]
    gs.discards_left = 0
    try:
        gs.discard_selected()
        assert False
    except ValueError:
        pass


def test_discard_redraws():
    gs = new_run()
    gs.selected_indices = [0, 1, 2]
    assert gs.discard_selected() == 3
    assert len(gs.hand) == 8 and len(gs.draw_pile) == 41 and gs.discards_left == 3


def test_blind_clear_and_fail():
    gs = new_run()
    gs.blind_score = 299
    assert not gs.check_blind_clear() and not gs.check_blind_failed()
    gs.hands_left = 0
    assert gs.check_blind_failed()
    gs.blind_score = 300
    assert gs.check_blind_clear() and not gs.check_blind_failed()


def test_cash_out():
    gs = new_run(DeckType.GREEN)
    gs.money, gs.hands_left = 30, 2
    # 3 reward + 5 interest (capped) + 2 hands * $3
    assert gs.cash_out() == 14 and gs.money == 44


def test_advance_blind_through_antes_to_win():
    gs = new_run()
    gs.blind_score, gs.hands_left = 999, 0
    gs.advance_blind()
    assert gs.current_blind == BlindKind.BIG and gs.blind_score == 0 and gs.hands_left == 4
    gs.advance_blind()
    gs.advance_blind()
    assert (gs.ante, gs.current_blind) == (2, BlindKind.SMALL)
    gs.ante, gs.current_blind = 8, BlindKind.BOSS
    gs.advance_blind()
    assert gs.won


def test_shop_buy_reroll_sell():
    gs = new_run()
    gs.open_shop()
    assert [i.kind for i in gs.shop_items] == [ShopItemKind.JOKER, ShopItemKind.JOKER, ShopItemKind.PLANET]
    gs.money = 10
    gs.shop_items = [ShopItem(ShopItemKind.JOKER, 5, joker=Joker.JOKER),
                     ShopItem(ShopItemKind.PLANET, 3, planet_target=PokerHand.PAIR)]
    assert gs.buy_item(5) == (False, "Invalid item")
    assert gs.buy_item(0)[0] and gs.money == 5 and gs.jokers[0].joker == Joker.JOKER
    assert gs.buy_item(0)[0] and gs.planet_levels[PokerHand.PAIR] == 2 and gs.money == 2
    assert gs.reroll() == (False, "Not enough money to reroll")
    assert gs.sell_joker(0)[0] and gs.money == 5 and gs.jokers == []
    assert gs.reroll()[0] and gs.money == 0 and gs.reroll_cost == 6


def test_buy_joker_needs_slot_and_money():
    gs = new_run()
    gs.shop_items = [ShopItem(ShopItemKind.JOKER, 5, joker=Joker.JOKER)]
    gs.money = 4
    assert gs.buy_item(0) == (False, "Not enough money")
    gs.money = 10
    gs.jokers = jk(*[Joker.JOKER] * gs.joker_slot_limit)
    assert gs.buy_item(0) == (False, "No joker slots left")


# cog parsing

def raises(fn, *args) -> bool:
    try:
        fn(*args)
    except ValueError:
        return True
    return False


def test_parse_card_indexes():
    assert parse_card_indexes("#1 #3", 8) == [0, 2]
    assert parse_card_indexes("2,4, 5", 8) == [1, 3, 4]


def test_parse_card_indexes_rejects_bad_input():
    for s in ("", "   ", "#a", "1.5", "#-1", "#0", "#9", "#1 #1", "1 #1"):
        assert raises(parse_card_indexes, s, 8), s


def test_parse_joker_index():
    assert parse_joker_index(" J2 ", 3) == 1
    assert parse_joker_index("j1", 3) == 0
    for s in ("", "2", "J0", "J4", "JJ1", "#1"):
        assert raises(parse_joker_index, s, 3), s


def test_renderer_falls_back_without_emojis():
    r = CardRenderer()
    c = Card(Rank.ACE, Suit.SPADES)
    assert r.emoji_name(c) == "A_of_spades"
    assert r.render_card(c) == "`A♠`"
    assert r.format("hi :x:") == "hi :x:"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
