import random

from config import config
# horse race: every horse moves with the same odds, so each wins 1 in 5

HORSES = ["Thunder", "Biscuit", "Comet", "Pickle", "Duchess"]
HORSE_PAYOUT = config.gambling.horse_payout  # fair would be 5x, the rest is the house edge
TRACK_LENGTH = config.gambling.horse_track_length

def race(rng=random) -> tuple[list[list[int]], int]:
    # (positions after each tick, winning horse index)
    positions = [0] * len(HORSES)
    ticks = [positions[:]]
    while max(positions) < TRACK_LENGTH:
        positions = [p + rng.choice((0, 1, 2, 3)) for p in positions]
        ticks.append(positions[:])
    leaders = [i for i, p in enumerate(positions) if p == max(positions)]
    # photo finish, picked at random so no horse is favoured
    return ticks, rng.choice(leaders)

def render_race(positions: list[int], winner: int | None = None) -> str:
    lines = []
    for i, (name, pos) in enumerate(zip(HORSES, positions)):
        pos = min(pos, TRACK_LENGTH)
        track = "·" * pos + ":horse_racing:" + "·" * (TRACK_LENGTH - pos)
        lines.append(f"`{i + 1}` {track}:checkered_flag: **{name}**" + (" :trophy:" if i == winner else ""))
    return "\n".join(lines)


# life war: two-colour conway's game of life, more cells at the end wins

LIFE_SIZE = config.gambling.life_size
LIFE_GENERATIONS = config.gambling.life_generations
LIFE_FRAME_EVERY = 3
LIFE_SEED_DENSITY = config.gambling.life_seed_density
LIFE_PAYOUT = config.gambling.life_payout  # fair would be 2x
EMPTY, RED, BLUE = 0, 1, 2
CELL_EMOJI = {EMPTY: ":black_large_square:", RED: ":red_square:", BLUE: ":blue_square:"}

def seed_life(rng=random) -> list[list[int]]:
    # each cell is equally likely to be either colour, so neither side is favoured
    return [[rng.choice((RED, BLUE)) if rng.random() < LIFE_SEED_DENSITY else EMPTY
             for _ in range(LIFE_SIZE)] for _ in range(LIFE_SIZE)]

def life_step(grid: list[list[int]]) -> list[list[int]]:
    # conway rules on a wrapping board, a new cell takes the colour most of its 3 parents have
    n = len(grid)
    nxt = [[EMPTY] * n for _ in range(n)]
    for y in range(n):
        for x in range(n):
            neighbours = [grid[(y + dy) % n][(x + dx) % n]
                          for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx]
            alive = [c for c in neighbours if c != EMPTY]
            if grid[y][x] != EMPTY:
                nxt[y][x] = grid[y][x] if len(alive) in (2, 3) else EMPTY
            elif len(alive) == 3:
                nxt[y][x] = RED if alive.count(RED) >= 2 else BLUE
    return nxt

def count_cells(grid: list[list[int]]) -> tuple[int, int]:
    flat = [c for row in grid for c in row]
    return flat.count(RED), flat.count(BLUE)

def life_war(rng=random) -> tuple[list[list[list[int]]], int]:
    # (frames to show, winner: RED, BLUE, or EMPTY for a draw)
    grid = seed_life(rng)
    frames = [grid]
    for generation in range(1, LIFE_GENERATIONS + 1):
        grid = life_step(grid)
        if generation % LIFE_FRAME_EVERY == 0:
            frames.append(grid)
    red, blue = count_cells(grid)
    return frames, RED if red > blue else BLUE if blue > red else EMPTY

def render_life(grid: list[list[int]]) -> str:
    red, blue = count_cells(grid)
    board = "\n".join("".join(CELL_EMOJI[c] for c in row) for row in grid)
    return f"{board}\n:red_square: {red}  vs  :blue_square: {blue}"
