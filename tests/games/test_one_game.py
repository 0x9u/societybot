import asyncio
from types import SimpleNamespace
import random
from collections import Counter

from utils.games.one_game import OneGame, Card, Player, new_deck, SKIP, REVERSE, DRAW2, WILD, WILD4
from cogs.games.one_game import card_key, parse_key


def game_with(*hands: list[Card], top: Card = Card("R", "5")) -> OneGame:
    game = OneGame(rng=random.Random(0))
    game.players = [Player(i + 1, f"p{i + 1}", list(h)) for i, h in enumerate(hands)]
    game.deck = new_deck(random.Random(1))
    game.pile, game.colour, game.turn, game.started = [top], top.colour or "R", 0, True
    return game


def test_deck():
    deck = new_deck(random.Random(0))
    assert len(deck) == 108
    counts = Counter(c.value for c in deck)
    assert counts["0"] == 4 and counts["7"] == 8 and counts[WILD] == 4 and counts[WILD4] == 4


def test_matching_rules():
    game = game_with([Card("R", "9"), Card("B", "5"), Card("G", "2"), Card(None, WILD)], [Card("Y", "1")])
    assert set(game.playable_cards(game.players[0])) == {Card("R", "9"), Card("B", "5"), Card(None, WILD)}
    assert game.play(1, Card("G", "2")) == "You can't play that card"
    assert game.play(2, Card("Y", "1")) == "It's not your turn"
    assert game.play(1, Card(None, WILD)) == "Pick a colour for your wild"
    assert game.play(1, Card(None, WILD), "G") is None and game.colour == "G" and game.turn == 1


def test_action_cards():
    three = lambda *first: game_with(list(first) + [Card("Y", "0")], [Card("Y", "1")], [Card("Y", "2")])
    game = three(Card("R", SKIP))
    game.play(1, Card("R", SKIP))
    assert game.turn == 2  # p2 skipped
    game = three(Card("R", REVERSE))
    game.play(1, Card("R", REVERSE))
    assert game.turn == 2 and game.direction == -1  # back the other way
    game = three(Card("R", DRAW2))
    game.play(1, Card("R", DRAW2))
    assert len(game.players[1].hand) == 3 and game.turn == 2  # p2 draws 2 and loses their go
    game = three(Card(None, WILD4))
    game.play(1, Card(None, WILD4), "B")
    assert len(game.players[1].hand) == 5 and game.colour == "B"
    # with two players reverse works like skip
    game = game_with([Card("R", REVERSE), Card("Y", "0")], [Card("Y", "1")])
    game.play(1, Card("R", REVERSE))
    assert game.turn == 0


def test_draw_then_play_or_pass():
    game = game_with([Card("G", "2")], [Card("Y", "1")])
    game.deck.append(Card("R", "7"))  # playable
    assert game.draw(1) is None and game.turn == 0 and game.drew
    assert game.playable_cards(game.players[0]) == [Card("R", "7")]
    assert game.pass_turn(1) is None and game.turn == 1
    game.deck.append(Card("G", "8"))  # not playable on red 5, turn passes by itself
    game.draw(2)
    assert game.turn == 0


def test_last_card_and_catch():
    game = game_with([Card("R", "1"), Card("R", "2"), Card("B", "3")], [Card("Y", "1")])
    game.play(1, Card("R", "1"))
    game.turn = 0
    game.play(1, Card("R", "2"))
    assert len(game.players[0].hand) == 1
    assert game.catch(99) == "You aren't in this game" and len(game.players[0].hand) == 1
    assert game.catch(2) is None and len(game.players[0].hand) == 3  # forgot to call it
    game = game_with([Card("R", "1"), Card("B", "3")], [Card("Y", "1")])
    game.call_last_card(1)
    game.play(1, Card("R", "1"))
    assert game.catch(2) == "Nobody to catch"


def test_win_and_leave():
    game = game_with([Card("R", "1")], [Card("Y", "1")], [Card("Y", "2")])
    game.play(1, Card("R", "1"))
    assert game.winner is game.players[0]
    game = game_with([Card("R", "1")], [Card("Y", "1")], [Card("Y", "2")])
    game.leave(1)  # leaves on their turn, next player goes
    assert game.current.id == 2 and not game.winner
    game.leave(3)
    assert game.winner.id == 2


def test_random_games_finish_and_keep_108_cards():
    rng = random.Random(5)
    for _ in range(100):
        game = OneGame(rng=rng)
        game.players = [Player(i, f"p{i}") for i in range(rng.randint(2, 6))]
        game.start()
        for _ in range(3000):
            if game.winner:
                break
            player = game.current
            if cards := game.playable_cards(player):
                card = rng.choice(cards)
                game.play(player.id, card, rng.choice("RYGB") if card.colour is None else None)
            elif game.drew:
                game.pass_turn(player.id)
            else:
                game.draw(player.id)
            assert len(game.deck) + len(game.pile) + sum(len(p.hand) for p in game.players) == 108
        assert game.winner is not None


def test_select_key_round_trip():
    for card, colour in ((Card("R", "5"), None), (Card("B", SKIP), None), (Card(None, WILD), "G"), (Card(None, WILD4), "Y")):
        assert parse_key(card_key(card, colour)) == (card, colour)
    assert card_key(Card(None, WILD)) == f"-|{WILD}|-"


def test_abandoned_game_ends():
    import cogs.games.one_game as one
    cog = one.OneGameCog(SimpleNamespace())  # type: ignore[arg-type]
    table = one.Table(1, 1)
    table.game = game_with([Card("R", "1")] * 3, [Card("B", "2")] * 3)
    table.view = SimpleNamespace(children=[], stop=lambda: None)  # type: ignore[assignment]
    cog.tables[1] = table

    async def run():
        async with table.lock:
            await cog.after_move(table)
        while 1 in cog.tables:
            await asyncio.sleep(0)

    real, one.TURN_SECONDS = one.TURN_SECONDS, 0
    try:
        asyncio.run(asyncio.wait_for(run(), 5))
    finally:
        one.TURN_SECONDS = real
    assert sum("(timed out)" in line for line in table.game.log) == 2  # one lap of timeouts then over


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
