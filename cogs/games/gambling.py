from utils.embeds import BRAND_COLOR, success_embed, fail_embed, error_embed, progress_bar
from utils.economy.economy import MIN_BET, MAX_SLOT_MULTIPLIER, spin, slots_payout
from utils.economy.house import place_bet, pay_out
from views import BlackJackView
from discord import app_commands, Attachment, Interaction, Embed, Color, File, HTTPException
from discord.utils import format_dt
from utils.categories import GAMES
from discord.ext import commands

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta, timezone
import io
import math
from collections import deque
import random
import tempfile
from pathlib import Path
from typing import Literal

from utils.games import fight as mugen
from config import config
from utils.games.fighters import (MAX_ARCHIVE, Downloader, FighterError, char_roots, extract_character, extract_stage,
                                  stage_defs, usable_fighter)
from views.gambling.fight import FightLobbyView
from utils.games.simulations import (HORSES, HORSE_PAYOUT, LIFE_PAYOUT, RED, BLUE, EMPTY, race, render_race,
                               life_war as run_life_war, render_life)

# discord rate limits message edits, ~1 a second is safe
FRAME_SECONDS = 1.2
SPINNING_REEL = "🌀"


def slot_line(reels: list[str]) -> str:
    return "┃ " + " ┃ ".join(reels) + " ┃"


async def animate(interaction: Interaction, frames: list[Embed], result: Embed):
    # coins already moved so a failed edit must still show how it ended
    message = await interaction.followup.send(embed=frames[0], wait=True)
    try:
        for frame in frames[1:] + [result]:
            await asyncio.sleep(FRAME_SECONDS)
            await message.edit(embed=frame)
    except HTTPException:
        await interaction.followup.send(embed=result)


def fight_problem() -> str | None:
    if not mugen.available():
        return "fights only run in the bot's docker image"
    if FIGHT_LOCK.locked():
        return "a fight's already on, wait for it to finish"
    return None


async def bot_owner(interaction: Interaction) -> bool:
    if not await interaction.client.is_owner(interaction.user):  # type: ignore[attr-defined]
        raise app_commands.CheckFailure("only the bot owner can pick fighters")
    return True


def matching(options: list[str], current: str, label) -> list[app_commands.Choice[str]]:
    current = current.lower()
    found = ((label(o), o) for o in options)
    return [app_commands.Choice(name=name[:100], value=o) for name, o in found
            if current in name.lower() or current in o.lower()][:25]


async def fighter_choices(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not await interaction.client.is_owner(interaction.user):  # type: ignore[attr-defined]
        return []
    return matching(mugen.fighters(), current, lambda c: f"{mugen.display_name(c)} ({c.rsplit('/', 2)[-2]})")


async def stage_choices(interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
    if not await interaction.client.is_owner(interaction.user):  # type: ignore[attr-defined]
        return []
    return matching(mugen.stages(), current, lambda s: s.rsplit("/", 1)[-1].removesuffix(".def"))


class Gambling(commands.GroupCog, name="gambling", description="gamble your coins away", group_extras={"category": GAMES}):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="blackjack", description="play blackjack")
    @app_commands.describe(bet="how many coins to bet")
    async def blackjack(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET]):
        await interaction.response.defer()
        await BlackJackView.create(self.bot.user.id, interaction, bet)

    @app_commands.command(name="coinflip", description="flip a coin, double or nothing")
    @app_commands.describe(bet="how many coins to bet", side="heads or tails")
    async def coinflip(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], side: Literal["heads", "tails"]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, 2):
            return
        result = random.choice(["heads", "tails"])
        if result == side:
            await pay_out(self.bot.user.id, interaction.user.id, 2 * bet)
            await interaction.followup.send(embed=success_embed(f"**{result}**, you won **{bet}** coins"))
        else:
            await interaction.followup.send(embed=fail_embed(f"**{result}**, you lost **{bet}** coins"))

    @app_commands.command(name="fight", description="bet on an AI vs AI mugen fight, streamed live")
    @app_commands.describe(mode="one fighter a side, or two fighting together")
    async def fight(self, interaction: Interaction, mode: Literal["1v1", "2v2"] = "1v1"):
        size = int(mode[0])
        if problem := fight_problem():
            await interaction.response.send_message(embed=error_embed(problem), ephemeral=True)
            return
        progress = {"done": 0, "new": []}

        async def refresh():
            with contextlib.suppress(HTTPException):
                await interaction.edit_original_response(
                    embed=loading_embed(progress["done"], 2 * size, progress["new"], lobby.pools()))
        lobby = FightLobbyView(("Red", "Blue"), self.bot.user.id, refresh)
        await interaction.response.send_message(embed=loading_embed(0, 2 * size, [], (0, 0)), view=lobby)
        chars_dir = mugen.IKEMEN_DIR / "chars"
        for done in range(1, 2 * size + 1):
            folder = await CHARACTERS.fetch(chars_dir / "dl", attempts=3)
            if folder and (char := mugen.char_def(folder)):
                progress["new"].append(char.relative_to(chars_dir).as_posix())
            progress["done"] = done
            await refresh()
        if (matchup := mugen.pick_matchup(size=size, new=progress["new"])) is None:
            await lobby.close()
            for user_id, coins in mugen.split_pool(lobby.bets, None).items():
                await pay_out(self.bot.user.id, user_id, coins)
            await interaction.edit_original_response(
                embed=error_embed(f"need at least {2 * size} fighters and a stage"
                                  + (", everyone got their coins back" if lobby.bets else "")), view=None)
            return
        await self.host_fight(interaction, *matchup, lobby=lobby)

    @app_commands.command(name="pickfight", description="(owner only) pick who fights, then the usual bets and fight")
    @app_commands.describe(red="red's fighter", blue="blue's fighter", red2="red's teammate, makes it 2v2",
                           blue2="blue's teammate, makes it 2v2", stage="where, random if left out")
    @app_commands.autocomplete(red=fighter_choices, blue=fighter_choices, red2=fighter_choices,
                               blue2=fighter_choices, stage=stage_choices)
    @app_commands.check(bot_owner)
    async def pickfight(self, interaction: Interaction, red: str, blue: str, red2: str | None = None,
                        blue2: str | None = None, stage: str | None = None):
        chars = [red, blue, *([red2, blue2] if red2 or blue2 else [])]
        roster = mugen.fighters()
        problem = fight_problem()
        if problem is None and None in chars:
            problem = "2v2 needs a teammate on both sides"
        if problem is None and (unknown := next((c for c in chars if c not in roster), None)):
            problem = f"no fighter called {unknown}, pick one from the list"
        if problem is None and stage is not None and stage not in mugen.stages():
            problem = f"no stage called {stage}, pick one from the list"
        if problem is None and stage is None and (stage := mugen.pick_stage()) is None:
            problem = "no stages to fight on"
        if problem:
            await interaction.response.send_message(embed=error_embed(problem), ephemeral=True)
            return
        assert stage is not None
        await self.host_fight(interaction, chars, stage)

    @app_commands.command(name="addfighter", description="(owner only) add a fighter by name, link or uploaded archive")
    @app_commands.describe(search="a fighter's name, looked up on mugendb and archive.org",
                           link="archive.org, mediafire, google drive, a .zip/.rar/.7z url, or a page with one on it",
                           file="a .zip, .rar or .7z with the fighter in it")
    @app_commands.check(bot_owner)
    async def addfighter(self, interaction: Interaction, search: str | None = None, link: str | None = None,
                         file: Attachment | None = None):
        problem = None if mugen.available() else "fights only run in the bot's docker image"
        if problem is None and [search, link, file].count(None) != 2:
            problem = "give it a search, a link or a file, one of the three"
        if problem is None and file is not None and file.size > MAX_ARCHIVE:
            problem = f"that's over {MAX_ARCHIVE // 1024 // 1024} MB"
        if problem:
            await interaction.response.send_message(embed=error_embed(problem), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        target = mugen.IKEMEN_DIR / "chars" / "dl"
        try:
            if file is not None:
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / Path(file.filename).name
                    await file.save(path)
                    folder = await CHARACTERS.add(target, file=path)
            elif search is not None:
                folder = await CHARACTERS.search(target, search)
            else:
                folder = await CHARACTERS.add(target, link=link)
        except FighterError as e:
            await interaction.followup.send(embed=error_embed(f"couldn't add it: {e}"), ephemeral=True)
            return
        char = mugen.char_def(folder)
        name = mugen.display_name(char.relative_to(mugen.IKEMEN_DIR / "chars").as_posix()) if char else folder.name
        await interaction.followup.send(embed=success_embed(f"added **{name}**, it's in /gambling pickfight now"),
                                        ephemeral=True)

    async def host_fight(self, interaction: Interaction, chars: list[str], stage: str,
                         lobby: FightLobbyView | None = None):
        """bets, the fight streamed live, payouts"""
        async with FIGHT_LOCK:
            # roster grows by one downloaded fighter and stage per fight, fetched alongside so a crashed fight
            # still adds them
            loaded = lobby is not None
            grow = asyncio.gather(*([] if loaded else [CHARACTERS.fetch(mugen.IKEMEN_DIR / "chars" / "dl")]),
                                  STAGES.fetch(mugen.IKEMEN_DIR / "stages" / "dl"), return_exceptions=True)
            if not interaction.response.is_done():
                await interaction.response.defer()
            fighters, names = fight_names(chars)
            closes = discord_time(BET_SECONDS)

            async def refresh():
                with contextlib.suppress(HTTPException):
                    await message.edit(embed=lobby_embed(names, bets.pools(), f"bets close {closes}"))
            if lobby is None:
                lobby = FightLobbyView(names, self.bot.user.id, refresh)
            else:
                lobby.rename(names)
                lobby.on_change = refresh
            bets: FightLobbyView = lobby
            first = lobby_embed(names, lobby.pools(), f"bets close {closes}")
            message = (await interaction.edit_original_response(embed=first, view=lobby) if loaded
                       else await interaction.followup.send(embed=first, view=lobby, wait=True))
            await asyncio.sleep(BET_SECONDS)
            await lobby.close()
            with contextlib.suppress(HTTPException):
                await message.edit(embed=lobby_embed(names, lobby.pools(), "bets closed, fight's starting"), view=lobby)

            log: deque[str] = deque(maxlen=LOG_LINES)
            latest: dict = {}

            async def on_lines(lines: list[str], state: dict):
                log.extend(lines)
                latest["state"] = state

            async def on_frame(frame: bytes):
                with contextlib.suppress(HTTPException):  # a dropped frame isnt worth stopping the fight for
                    await message.edit(embed=fight_embed(names, fighters, latest.get("state"), log),
                                       attachments=[File(io.BytesIO(frame), "fight.gif")], view=None)

            result = await mugen.run_fight(chars, stage, fighters, on_lines, on_frame)
            payouts = mugen.split_pool(lobby.bets, result.winner)
            for user_id, coins in payouts.items():
                await pay_out(self.bot.user.id, user_id, coins)

            if result.winner is None:
                summary = "no winner, everyone got their coins back" if lobby.bets else "no winner"
            else:
                summary = f"**{names[result.winner]}** wins!"
                if lobby.bets and not any(side == result.winner for side, _ in lobby.bets.values()):
                    summary += "\nnobody backed them, everyone got their coins back"
            if payouts and result.winner is not None and any(s == result.winner for s, _ in lobby.bets.values()):
                summary += "\n" + "\n".join(
                    f"<@{u}> +{c:,}" for u, c in sorted(payouts.items(), key=lambda x: -x[1])[:10])
            final = fight_embed(names, fighters, latest.get("state"), log)
            final.description = summary + "\n\n" + "\n".join(list(log)[-4:])
            final.color = Color.gold()
            final.set_image(url=None)
            with contextlib.suppress(HTTPException):
                await message.edit(embed=final, attachments=[])
            if result.replay:
                try:
                    await interaction.followup.send("replay", file=File(io.BytesIO(result.replay), "fight.mp4"))
                except HTTPException as e:
                    logging.warning("replay upload (%d bytes) failed: %s", len(result.replay), e)
            with contextlib.suppress(Exception):  # a failed download just means no new face
                await grow

    @app_commands.command(name="slots", description="spin the slots")
    @app_commands.describe(bet="how many coins to bet")
    async def slots(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, MAX_SLOT_MULTIPLIER):
            return
        reels = spin()
        payout = slots_payout(reels, bet)
        await pay_out(self.bot.user.id, interaction.user.id, payout)
        line = slot_line(reels)
        if payout > bet:
            result = success_embed(f"{line}\nu won **{payout - bet}** coins")
        elif payout == bet:
            result = success_embed(f"{line}\ntwo of a kind, you get your bet back")
        else:
            result = fail_embed(f"{line}\nu lost **{bet}** coins")

        await animate(interaction, [Embed(title="Spinning...", color=BRAND_COLOR,
                                          description=slot_line(reels[:i] + [SPINNING_REEL] * (len(reels) - i)))
                                    for i in range(len(reels))], result)

    @app_commands.command(name="horse_race", description=f"bet on a horse and watch the race live ({HORSE_PAYOUT}x if it wins)")
    @app_commands.describe(bet="how many coins to bet", horse="your horse")
    @app_commands.choices(horse=[app_commands.Choice(name=f"{i + 1}. {name}", value=i) for i, name in enumerate(HORSES)])
    async def horse_race(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], horse: int):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, math.ceil(HORSE_PAYOUT)):
            return
        ticks, winner = race()
        # paid before animation so a failed edit cant eat a win
        won = winner == horse
        payout = int(bet * HORSE_PAYOUT) if won else 0
        await pay_out(self.bot.user.id, interaction.user.id, payout)
        title = f"{interaction.user.display_name} bet {bet} on {HORSES[horse]}"
        result = (f"**{HORSES[winner]}** wins, you won **{payout - bet}** coins" if won
                  else f"**{HORSES[winner]}** wins, {HORSES[horse]} let you down, you lost **{bet}** coins")
        await animate(interaction, [Embed(title=title, description=render_race(p), color=Color.blurple()) for p in ticks],
                      Embed(title=title, description=f"{render_race(ticks[-1], winner)}\n\n{result}",
                            color=Color.green() if won else Color.red()))

    @app_commands.command(name="life_war", description=f"bet on red or blue in a game of life battle ({LIFE_PAYOUT}x if your colour wins)")
    @app_commands.describe(bet="how many coins to bet", colour="side with more cells at the end wins")
    async def life_war(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], colour: Literal["red", "blue"]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, math.ceil(LIFE_PAYOUT)):
            return
        frames, winner = run_life_war()
        pick = RED if colour == "red" else BLUE
        if winner == EMPTY:
            payout, result = bet, "draw, you get your bet back"
        elif winner == pick:
            payout = int(bet * LIFE_PAYOUT)
            result = f"**{colour}** takes over, you won **{payout - bet}** coins"
        else:
            payout, result = 0, f"**{'blue' if pick == RED else 'red'}** wins, you lost **{bet}** coins"
        await pay_out(self.bot.user.id, interaction.user.id, payout)  # before animation so a failed edit cant eat a win
        title = f"{interaction.user.display_name} bet {bet} on {colour}"
        await animate(interaction, [Embed(title=title, description=render_life(g), color=Color.blurple()) for g in frames],
                      Embed(title=title, description=f"{render_life(frames[-1])}\n\n{result}",
                            color=Color.green() if payout > bet else Color.light_grey() if payout else Color.red()))

# one at a time, each fight is a whole software-rendered game
FIGHT_LOCK = asyncio.Lock()
BET_SECONDS = 45
LOG_LINES = 8
CHARACTERS = Downloader(config.gambling.fight_character_links, char_roots, extract_character, usable_fighter)
STAGES = Downloader(config.gambling.fight_stage_links, stage_defs, extract_stage,
                    lambda folder: any(mugen.ini_ok(d) for d in folder.glob("*.def")))


def discord_time(seconds: int) -> str:
    return format_dt(datetime.now(timezone.utc) + timedelta(seconds=seconds), "R")


def fight_names(chars: list[str]) -> tuple[list[str], tuple[str, str]]:
    """each fighter's name in slot order, and the two sides' names to bet on"""
    fighters = [mugen.display_name(c) for c in chars]
    a, b = mugen.team_name(fighters, 0), mugen.team_name(fighters, 1)
    return fighters, ((a, b) if a != b else (f"{a} (red)", f"{b} (blue)"))


def loading_embed(done: int, total: int, new: list[str], pools: tuple[int, int]) -> Embed:
    found = "\n".join(f"+ **{mugen.display_name(c)}**" for c in new)
    embed = Embed(title="Loading fighters", color=BRAND_COLOR,
                  description=progress_bar(done, total) + (f"\n{found}" if found else ""))
    for side, name in enumerate(("Red", "Blue")):
        embed.add_field(name=name, value=f"**{pools[side]:,}** coins on them")
    return embed


def lobby_embed(names: tuple[str, str], pools: tuple[int, int], status: str) -> Embed:
    embed = Embed(title=f"{names[0]} vs {names[1]}", description=status, color=Color.dark_red())
    for side in (0, 1):
        embed.add_field(name=names[side], value=f"**{pools[side]:,}** coins on them")
    return embed


def fight_embed(names: tuple[str, str], fighters: list[str], state: dict | None, log: deque[str]) -> Embed:
    embed = Embed(title=f"{names[0]} vs {names[1]}", color=Color.dark_red(),
                  description="\n".join(log) or "fighters walking in...")
    if state is not None:
        for side in (0, 1):
            # a bar per fighter, named in 2v2 so you can tell teammates apart
            bars = [(f"{fighters[i]} " if len(fighters) > 2 else "")
                    + progress_bar(state[f"p{i + 1}"]["life"], state[f"p{i + 1}"]["lifemax"])
                    for i in range(side, len(fighters), 2)]
            embed.add_field(name=names[side], value="\n".join(bars) + f"\nrounds won: {state[f'p{side + 1}']['rounds']}")
    embed.set_image(url="attachment://fight.gif")
    return embed


async def setup(bot):
    await bot.add_cog(Gambling(bot))
