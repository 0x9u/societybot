import random
from collections import Counter

from utils.games.mafia import Mafia, Player, roles_for, MAFIA, DOCTOR, DETECTIVE, VILLAGER, SKIP
from utils.games.mafia import plurality


def game_with(*roles: str) -> Mafia:
    game = Mafia(rng=random.Random(0))
    game.players = [Player(i + 1, f"p{i + 1}", role) for i, role in enumerate(roles)]
    game.day = 1
    game.phase = "night"
    return game


def test_role_counts():
    for n in range(4, 17):
        roles = Counter(roles_for(n))
        assert sum(roles.values()) == n
        assert roles[MAFIA] == max(1, n // 4) and roles[MAFIA] < n - roles[MAFIA]
        assert roles[DOCTOR] == (n >= 5) and roles[DETECTIVE] == (n >= 6)


def test_night_kill_save_and_detective():
    game = game_with(MAFIA, DOCTOR, DETECTIVE, VILLAGER, VILLAGER, VILLAGER)
    assert game.night_action(1, 1) == "You can't pick them right now"  # mafia can't kill mafia
    game.night_action(1, 4)
    game.night_action(2, 4)  # doctor saves the target
    assert game.night_action(3, 1) == "**p1** is :knife: **mafia**"
    assert game.night_action(3, 4) == "You can't pick them right now"  # one check a night
    assert game.night_done()
    assert game.resolve_night() is None and game.player(4).alive and game.phase == "day"


def test_day_vote_needs_clear_leader():
    game = game_with(MAFIA, VILLAGER, VILLAGER, VILLAGER, VILLAGER)
    game.phase = "day"
    game.vote(1, 2)
    game.vote(2, 1)
    game.vote(3, SKIP)
    game.vote(4, SKIP)
    game.vote(5, 1)
    # p1 has 2, skip has 2, so nobody goes
    assert game.resolve_day() is None and game.phase == "night" and game.day == 2


def test_town_wins_by_lynching_mafia():
    game = game_with(MAFIA, VILLAGER, VILLAGER, VILLAGER)
    game.phase = "day"
    for voter in (2, 3, 4):
        game.vote(voter, 1)
    assert game.resolve_day().id == 1 and game.winner == "town" and game.phase == "over"


def test_mafia_wins_at_parity():
    game = game_with(MAFIA, VILLAGER, VILLAGER, VILLAGER)
    game.night_action(1, 2)
    game.resolve_night()
    assert game.winner is None  # 1 mafia vs 2 town
    game.vote(1, 3)
    game.vote(4, 3)
    game.vote(3, 1)
    game.resolve_day()
    assert game.winner == "mafia"


def test_dead_and_leaving_players():
    game = game_with(MAFIA, VILLAGER, VILLAGER, VILLAGER, VILLAGER)
    game.night_action(1, 2)
    game.resolve_night()
    assert game.vote(2, 1) == "You can't vote right now"  # dead
    game.leave(1)
    assert game.winner == "town"


def test_games_always_end():
    rng = random.Random(3)
    for _ in range(200):
        game = Mafia(rng=rng)
        game.players = [Player(i, f"p{i}") for i in range(rng.randint(4, 16))]
        game.start()
        for _ in range(100):
            if game.phase == "over":
                break
            if game.phase == "night":
                for p in game.alive():
                    if targets := game.targets(p.id):
                        game.night_action(p.id, rng.choice(targets).id)
                assert game.night_done()
                game.resolve_night()
            else:
                for p in game.alive():
                    game.vote(p.id, rng.choice([SKIP, *[t.id for t in game.targets(p.id)]]))
                game.resolve_day()
        assert game.phase == "over" and game.winner in ("mafia", "town")


def test_plurality():
    assert plurality([]) is None
    assert plurality([3, 3, 1], random.Random(0)) == 3
    rng = random.Random(0)
    assert {plurality([1, 2, 2, 1], rng) for _ in range(50)} == {1, 2}  # ties are random


def test_nobody_acted():
    game = game_with(MAFIA, DOCTOR, VILLAGER, VILLAGER)
    assert game.nobody_acted()
    game.night_action(2, 3)
    assert not game.nobody_acted()
    game.resolve_night()
    assert game.nobody_acted()
    game.vote(3, SKIP)
    assert not game.nobody_acted()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
