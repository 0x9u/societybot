import asyncio
import contextlib
import json
import logging
import os
import random
import shutil
import tempfile
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

IKEMEN_DIR = Path(os.getenv("IKEMEN_DIR", "/opt/ikemen"))
BINARY = "Ikemen_GO_Linux"
MOD = Path(__file__).with_name("fightlog.lua")
WIDTH, HEIGHT = 640, 480
FIGHT_TIMEOUT = 480  # 3 timed-out rounds run ~5 min, a stuck engine still ends
REPLAY_LIMIT = 9 * 1024 * 1024  # under discord's default upload cap
FIGHT, ROUND_OVER = 2, 3  # roundState values


def available() -> bool:
    return (IKEMEN_DIR / BINARY).is_file() and shutil.which("Xvfb") is not None and shutil.which("ffmpeg") is not None


def char_def(folder: Path) -> Path | None:
    named = folder / f"{folder.name}.def"
    if named.is_file():
        return named
    for path in sorted(folder.glob("*.def")):
        with contextlib.suppress(OSError):
            if "[files]" in path.read_text(errors="ignore").lower():
                return path
    return None


def fighters(chars: Path | None = None) -> list[str]:
    chars = chars or IKEMEN_DIR / "chars"
    folders = [f for f in chars.iterdir() if f.is_dir() and f.name != "dl"] if chars.is_dir() else []
    if (chars / "dl").is_dir():
        folders += [f for f in (chars / "dl").iterdir() if f.is_dir()]
    found = (char_def(f) for f in folders)
    return sorted(str(d.relative_to(chars)).replace("\\", "/") for d in found if d is not None)


def display_name(char: str, chars: Path | None = None) -> str:
    path = (chars or IKEMEN_DIR / "chars") / char
    with contextlib.suppress(OSError):
        found = {}
        for raw in path.read_text(errors="ignore").splitlines():
            key, _, value = raw.split(";", 1)[0].partition("=")
            if key.strip().lower() in ("name", "displayname") and value.strip():
                found.setdefault(key.strip().lower(), value.strip().strip('"'))
        if found:
            return (found.get("displayname") or found["name"])[:60]
    return Path(char).parent.name


def ini_ok(path: Path) -> bool:
    """ikemen panics on a line with an unclosed quote, so those defs can't be used"""
    with contextlib.suppress(OSError):
        lines = path.read_text(errors="ignore").splitlines()
        return not any(line.count('"') % 2 for line in lines if not line.lstrip().startswith(";"))
    return False


def stages(stage_dir: Path | None = None) -> list[str]:
    # 3d stages render far too slowly without a gpu
    stage_dir = stage_dir or IKEMEN_DIR / "stages"
    found = [*stage_dir.glob("*.def"), *stage_dir.glob("dl/*/*.def")]  # dl/ holds downloaded ones
    return sorted(f"stages/{d.relative_to(stage_dir).as_posix()}" for d in found
                  if not d.with_suffix(".glb").exists() and ini_ok(d))


def parse(line: str) -> dict | None:
    if not line.startswith("FIGHTLOG "):
        return None
    try:
        return json.loads(line[len("FIGHTLOG "):])
    except json.JSONDecodeError:
        return None


def team_name(names: list[str], team: int) -> str:
    # names go in engine slot order, p1 p2 p3 p4: even slots are team 0, odd ones team 1
    return " & ".join(names[team::2])


def narrate(prev: dict | None, cur: dict, names: list[str]) -> list[str]:
    lines = []
    slots = [f"p{i + 1}" for i in range(len(names))]
    if cur["state"] == FIGHT and (prev is None or prev["state"] != FIGHT or prev["round"] != cur["round"]):
        lines.append(f"**round {cur['round']}**, fight!")
    if prev is not None and prev["round"] == cur["round"]:
        for i, slot in enumerate(slots):
            damage = prev[slot]["life"] - cur[slot]["life"]
            if damage > 0:
                other = 1 - i % 2
                combo = max(cur[s]["combo"] for s in slots[other::2])
                verb = "hit" if len(names) > 2 else "hits"
                lines.append(f"{team_name(names, other)} {verb} {names[i]} for {damage}"
                             + (f" ({combo} hit combo)" if combo > 1 else ""))
    if cur["state"] == ROUND_OVER and (prev is None or prev["state"] != ROUND_OVER):
        winners = [team for team in (0, 1) if any(cur[s]["win"] for s in slots[team::2])]
        if len(winners) == 1:
            team = [cur[s] for s in slots[winners[0]::2]]
            how = (" with a perfect" if any(p["perfect"] for p in team) else " by KO" if any(p["ko"] for p in team)
                   else " on time")
            verb = "take" if len(names) > 2 else "takes"
            lines.append(f"**{team_name(names, winners[0])}** {verb} round {cur['round']}{how}")
        else:
            lines.append(f"round {cur['round']} is a draw")
    return lines


def winner(state: dict | None) -> int | None:
    if state is None or not state["over"]:
        return None
    rounds = (state["p1"]["rounds"], state["p2"]["rounds"])
    return None if rounds[0] == rounds[1] else 0 if rounds[0] > rounds[1] else 1


def split_pool(bets: dict[int, tuple[int, int]], won: int | None) -> dict[int, int]:
    """parimutuel: {user: (side, stake)} to {user: payout}. winners share the whole pool by stake,
    a draw or nobody backing the winner refunds everyone"""
    pool = sum(stake for _, stake in bets.values())
    backing = sum(stake for side, stake in bets.values() if side == won)
    if won is None or backing == 0:
        return {user: stake for user, (_, stake) in bets.items()}
    return {user: stake * pool // backing for user, (side, stake) in bets.items() if side == won}


@dataclass
class FightResult:
    winner: int | None
    log: list[str] = field(default_factory=list)
    replay: bytes | None = None


def install_mod() -> None:
    target = IKEMEN_DIR / "external" / "mods" / MOD.name
    if not target.exists() or target.read_bytes() != MOD.read_bytes():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(MOD, target)


def repair_stats(save: Path | None = None) -> None:
    """ikemen rewrites save/stats.json after every match and crashes on launch if a kill left it half written"""
    stats = (save or IKEMEN_DIR / "save") / "stats.json"
    try:
        json.loads(stats.read_text())
    except (OSError, ValueError):
        stats.parent.mkdir(parents=True, exist_ok=True)
        stats.write_text("{}")


async def grab_clip(display: str, seconds: float) -> bytes | None:
    proc = await asyncio.create_subprocess_exec(
        # -t before -i ends the input, after it palettegen waits forever for an end that never comes
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0", "-framerate", "12",
        "-video_size", f"{WIDTH}x{HEIGHT}", "-t", str(seconds), "-i", display,
        # one pass palette, gifs only get 256 colours
        "-vf", "fps=10,scale=360:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse",
        "-f", "gif", "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        await stop(proc)
        raise
    return out or None


async def stop(proc: asyncio.subprocess.Process | None, graceful: bytes | None = None) -> None:
    if proc is None or proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, BrokenPipeError, ConnectionResetError):
        if graceful is not None and proc.stdin is not None:
            proc.stdin.write(graceful)  # lets ffmpeg finish the file
            await proc.stdin.drain()
        else:
            proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 10)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def shrink(src: Path, dst: Path, limit: int) -> bool:
    probe = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await probe.communicate()
    try:
        seconds = float(out.decode().strip())
    except ValueError:
        logging.warning("replay %s has no duration, can't shrink it", src)
        return False
    kbps = int(limit * 8 * 0.85 / seconds / 1000)
    if kbps < 40:
        logging.warning("replay is %.0fs, too long to fit %d bytes", seconds, limit)
        return False
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
        "-vf", "scale=" + ("480:-2" if kbps >= 150 else "320:-2"), "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k", "-pix_fmt", "yuv420p",
        "-an", "-movflags", "+faststart", str(dst),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        logging.warning("shrinking replay failed: %s", err.decode(errors="ignore").strip()[-300:])
        return False
    return dst.exists() and 0 < dst.stat().st_size <= limit


async def run_fight(chars: list[str], stage: str, names: list[str],
                    on_lines: Callable[[list[str], dict], Awaitable[None]],
                    on_frame: Callable[[bytes], Awaitable[None]], frame_seconds: float = 3.0) -> FightResult:
    """chars and names in slot order: p1 p2 for 1v1, p1 p2 p3 p4 for 2v2 (p3 with p1, p4 with p2)"""
    install_mod()
    repair_stats()
    result = FightResult(winner=None)
    xvfb = engine = recorder = None
    engine_out: deque[str] = deque(maxlen=15)  # the engine's own messages, logged when a fight goes wrong
    with tempfile.TemporaryDirectory() as tmp:
        replay = Path(tmp) / "replay.mp4"
        try:
            # -displayfd: xvfb picks a free display and prints it once it's ready. a fixed number can be held
            # by a lock file a killed fight left behind, and then the engine has no screen and quits at once
            xvfb = await asyncio.create_subprocess_exec(
                "Xvfb", "-displayfd", "1", "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-nolisten", "tcp",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            assert xvfb.stdout is not None
            number = (await asyncio.wait_for(xvfb.stdout.readline(), 15)).decode().strip()
            if not number.isdigit():
                logging.warning("xvfb didn't start, fight called off")
                return result  # no winner, the caller refunds the bets
            display = f":{number}"
            env = {**os.environ, "DISPLAY": display, "LD_LIBRARY_PATH": str(IKEMEN_DIR / "lib")}
            engine = await asyncio.create_subprocess_exec(
                # more than one a side makes it simul, teammates fight at the same time. a random ai level
                # each, so the same matchup doesn't always end the same way
                f"./{BINARY}", *(arg for i, char in enumerate(chars, 1) for arg in (f"-p{i}", char, f"-p{i}.ai", str(random.randint(5, 8)))),
                "-s", stage,
                "-loadmotif", "-nosound", "-nomusic", "-nojoy", "-windowed",
                "-width", str(WIDTH), "-height", str(HEIGHT),
                cwd=IKEMEN_DIR, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            recorder = await asyncio.create_subprocess_exec(
                "ffmpeg", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0", "-framerate", "12",
                "-video_size", f"{WIDTH}x{HEIGHT}", "-i", display, "-vf", "scale=480:-2", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(replay),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)

            async def frames():
                # the next clip records while the last one uploads, so nothing gets skipped
                clip = asyncio.create_task(grab_clip(display, frame_seconds))
                try:
                    while True:
                        data = await clip
                        clip = asyncio.create_task(grab_clip(display, frame_seconds))
                        if data is not None:
                            await on_frame(data)
                finally:
                    clip.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await clip

            async def read():
                prev = None
                assert engine is not None and engine.stdout is not None
                async for raw in engine.stdout:
                    line = raw.decode(errors="ignore").strip()
                    if (state := parse(line)) is None:
                        engine_out.append(line)
                        if line.startswith("Panic:"):  # it sits on an error screen instead of quitting
                            break
                        continue
                    if lines := narrate(prev, state, names):
                        result.log += lines
                        await on_lines(lines, state)
                    prev = state
                return prev

            framer = asyncio.create_task(frames())
            try:
                last = await asyncio.wait_for(read(), FIGHT_TIMEOUT)
                result.winner = winner(last)
            except TimeoutError:
                pass  # no winner, bets get refunded
            finally:
                framer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await framer
        finally:
            await stop(engine)
            await stop(recorder, graceful=b"q")
            await stop(xvfb)
        if result.winner is None:
            logging.warning("fight %s on %s had no winner, engine said:\n%s",
                            " vs ".join(chars), stage, "\n".join(engine_out))
        if not replay.exists() or replay.stat().st_size == 0:
            logging.warning("fight recorded no replay")
        elif replay.stat().st_size <= REPLAY_LIMIT:
            result.replay = replay.read_bytes()
        elif await shrink(replay, small := Path(tmp) / "small.mp4", REPLAY_LIMIT):
            result.replay = small.read_bytes()
        else:
            logging.warning("replay is %d bytes and wouldn't shrink under %d, not sent",
                            replay.stat().st_size, REPLAY_LIMIT)
    return result


# who fought lately sits out while there's anyone else, so the same faces don't keep coming back
RECENT_FIGHTERS: deque[str] = deque(maxlen=12)
RECENT_STAGES: deque[str] = deque(maxlen=4)


def fresh(options: list[str], recent: deque[str], need: int) -> list[str]:
    rested = [o for o in options if o not in recent]
    return rested if len(rested) >= need else options


def pick_stage(rng=random) -> str | None:
    arenas = stages()
    arenas = fresh([s for s in arenas if s.startswith("stages/dl/")] or arenas, RECENT_STAGES, 1)  # stock ones are kfm's
    if not arenas:
        return None
    RECENT_STAGES.append(stage := rng.choice(arenas))
    return stage


def pick_matchup(rng=random, size: int = 1, new: list[str] = ()) -> tuple[list[str], str] | None:
    """size fighters a side, in slot order, and a stage"""
    roster = fighters()
    new = [c for c in dict.fromkeys(new) if c in roster][:2 * size]
    downloaded = [c for c in roster if c.startswith("dl/")]
    # the engine's stock roster is just kung fu man variants, only there until downloads arrive
    roster = [c for c in (downloaded if len(downloaded) >= 2 * size else roster) if c not in new]
    roster = fresh(roster, RECENT_FIGHTERS, 2 * size - len(new))
    if len(new) + len(roster) < 2 * size or (stage := pick_stage(rng)) is None:
        return None
    chars = new + rng.sample(roster, 2 * size - len(new))
    rng.shuffle(chars)
    RECENT_FIGHTERS.extend(chars)
    return chars, stage
