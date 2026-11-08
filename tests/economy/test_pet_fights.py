import random

from utils.economy.pet_fights import (PET_STATS, HUNGRY_ATTACK, LEVEL_EVERY_WINS, LEVEL_BONUS, MAX_LEVEL, MAX_ROUNDS,
                                      Fighter, level_for, fighter, fight, health_bar)

KIND = next(iter(PET_STATS))


def test_level_for():
    assert level_for(0) == 1
    assert level_for(LEVEL_EVERY_WINS - 1) == 1
    assert level_for(LEVEL_EVERY_WINS) == 2
    assert level_for(10 ** 9) == MAX_LEVEL


def test_fighter_boosts():
    hp, attack, speed = PET_STATS[KIND]
    base = fighter("a", KIND, 0, True)
    assert (base.max_hp, base.hp, base.attack, base.speed) == (hp, hp, attack, speed)
    assert fighter("a", KIND, 0, False).attack == attack * HUNGRY_ATTACK
    levelled = fighter("a", KIND, LEVEL_EVERY_WINS, True)
    assert levelled.max_hp == round(hp * (1 + LEVEL_BONUS)) and levelled.attack == attack * (1 + LEVEL_BONUS)


def test_fight_is_deterministic_and_frames_track_hp():
    def run(seed):
        return fight(fighter("a", KIND, 0, True), fighter("b", KIND, 0, True), random.Random(seed))
    frames, winner = run(1)
    assert (frames, winner) == run(1)
    assert winner in (0, 1)
    assert frames[0][:2] == (PET_STATS[KIND][0],) * 2
    assert len(frames) <= 1 + 2 * MAX_ROUNDS
    if len(frames) < 1 + 2 * MAX_ROUNDS:  # knockout, loser ends on 0
        assert frames[-1][1 - winner] == 0 and frames[-1][winner] > 0


def test_faster_fighter_swings_first():
    for seed in range(20):
        slow, fast = Fighter("slow", KIND, 10 ** 6, 1, 1), Fighter("fast", KIND, 10 ** 6, 1, 99)
        line = fight(slow, fast, random.Random(seed))[0][1][2]
        assert line.startswith("**fast** hits") or line.startswith("**slow** dodges"), line


def test_max_rounds_falls_back_to_health_share():
    # zero attack, nobody can go down
    a = Fighter("a", KIND, 100, 0, 5)
    b = Fighter("b", KIND, 200, 0, 5)
    a.hp, b.hp = 60, 100  # 60% vs 50%
    frames, winner = fight(a, b, random.Random(0))
    assert winner == 0 and len(frames) == 1 + 2 * MAX_ROUNDS
    a.hp = 50  # equal share goes to a
    assert fight(a, b, random.Random(0))[1] == 0
    a.hp = 40
    assert fight(a, b, random.Random(0))[1] == 1


def test_health_bar():
    assert health_bar(100, 100) == ":green_square:" * 12 + " 100/100"
    assert health_bar(0, 100) == ":black_large_square:" * 12 + " 0/100"
    assert health_bar(-5, 100).startswith(":black_large_square:" * 12)
    assert health_bar(50, 100, width=4) == ":green_square::green_square::black_large_square::black_large_square: 50/100"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
