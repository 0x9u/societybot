import random
from collections import Counter

from utils.games.simulations import (HORSES, HORSE_PAYOUT, LIFE_PAYOUT, TRACK_LENGTH, RED, BLUE, EMPTY,
                               race, render_race, life_step, life_war, render_life)
from utils.games.simulations import LIFE_SIZE, seed_life, count_cells


def test_race_is_fair():
    rng = random.Random(0)
    runs = 5000
    wins = Counter(race(rng)[1] for _ in range(runs))
    for i in range(len(HORSES)):
        assert abs(wins[i] / runs - 1 / len(HORSES)) < 0.025, wins
    assert HORSE_PAYOUT / len(HORSES) < 1  # house edge


def test_race_finishes():
    ticks, winner = race(random.Random(1))
    assert max(ticks[-1]) >= TRACK_LENGTH and ticks[-1][winner] == max(ticks[-1])
    assert ":trophy:" in render_race(ticks[-1], winner)
    assert len(ticks) < 60  # keeps the live animation short


def test_life_rules():
    # a blinker flips between horizontal and vertical
    n = 6
    grid = [[0] * n for _ in range(n)]
    for x in (1, 2, 3):
        grid[2][x] = RED
    flipped = life_step(grid)
    assert [flipped[y][2] for y in (1, 2, 3)] == [RED, RED, RED] and flipped[2][1] == EMPTY
    # a birth takes the majority colour of its parents
    grid = [[0] * n for _ in range(n)]
    grid[1][1], grid[1][2], grid[1][3] = RED, BLUE, BLUE
    assert life_step(grid)[0][2] == BLUE


def test_life_war_is_fair():
    rng = random.Random(0)
    runs = 300
    results = Counter(life_war(rng)[1] for _ in range(runs))
    decided = results[RED] + results[BLUE]
    assert abs(results[RED] / decided - 0.5) < 0.1, results
    # paying 1.9x on a win and refunding draws still leaves the house an edge
    expected = (results[RED] / runs) * LIFE_PAYOUT + results[EMPTY] / runs
    assert expected < 1, expected
    frames, _ = life_war(random.Random(2))
    assert "vs" in render_life(frames[-1]) and len(frames) <= 15


def test_seed_life_and_count_cells():
    assert count_cells([]) == (0, 0)
    assert count_cells([[RED, EMPTY], [BLUE, RED]]) == (2, 1)
    grid = seed_life(random.Random(0))
    assert len(grid) == LIFE_SIZE and all(len(row) == LIFE_SIZE for row in grid)
    assert {c for row in grid for c in row} <= {RED, BLUE, EMPTY}
    assert grid == seed_life(random.Random(0))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
