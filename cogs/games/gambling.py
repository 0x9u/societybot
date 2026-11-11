from utils.embeds import BRAND_COLOR, success_embed, fail_embed
from utils.economy.economy import MIN_BET, MAX_SLOT_MULTIPLIER, spin, slots_payout
from utils.economy.house import place_bet, pay_out
from views import BlackJackView
from discord import app_commands, Interaction, Embed, Color, HTTPException
from utils.categories import GAMES
from discord.ext import commands

import asyncio
import math
import random
from typing import Literal

from utils.games.simulations import (HORSES, HORSE_PAYOUT, LIFE_PAYOUT, RED, BLUE, EMPTY, race, render_race,
                               life_war as run_life_war, render_life)

# discord rate limits message edits, about one a second is safe
FRAME_SECONDS = 1.2
SPINNING_REEL = "🌀"


def slot_line(reels: list[str]) -> str:
    return "🎰 ┃ " + " ┃ ".join(reels) + " ┃"


async def animate(interaction: Interaction, frames: list[Embed], result: Embed):
    # the coins have already moved, so a failed edit must still show how it ended
    message = await interaction.followup.send(embed=frames[0], wait=True)
    try:
        for frame in frames[1:] + [result]:
            await asyncio.sleep(FRAME_SECONDS)
            await message.edit(embed=frame)
    except HTTPException:
        await interaction.followup.send(embed=result)


class Gambling(commands.GroupCog, name="gambling", description="Gambling commands", group_extras={"category": GAMES}):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="blackjack", description="Play a game of blackjack")
    @app_commands.describe(bet="The amount of coins you want to bet")
    async def blackjack(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET]):
        await interaction.response.defer()
        await BlackJackView.create(self.bot.user.id, interaction, bet)

    @app_commands.command(name="coinflip", description="Flip a coin, double or nothing.")
    @app_commands.describe(bet="The amount of coins you want to bet", side="Heads or tails")
    async def coinflip(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], side: Literal["heads", "tails"]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, 2):
            return
        result = random.choice(["heads", "tails"])
        if result == side:
            await pay_out(self.bot.user.id, interaction.user.id, 2 * bet)
            await interaction.followup.send(embed=success_embed(f"It's **{result}**! You won **{bet}** coins :coin:"))
        else:
            await interaction.followup.send(embed=fail_embed(f"It's **{result}**. You lost **{bet}** coins :skull:"))

    @app_commands.command(name="slots", description="Spin the slot machine.")
    @app_commands.describe(bet="The amount of coins you want to bet")
    async def slots(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, MAX_SLOT_MULTIPLIER):
            return
        reels = spin()
        payout = slots_payout(reels, bet)
        await pay_out(self.bot.user.id, interaction.user.id, payout)
        line = slot_line(reels)
        if payout > bet:
            result = success_embed(f"{line}\nYou won **{payout - bet}** coins! :slot_machine:")
        elif payout == bet:
            result = success_embed(f"{line}\nTwo of a kind, you got your bet back")
        else:
            result = fail_embed(f"{line}\nYou lost **{bet}** coins")

        await animate(interaction, [Embed(title="🎰 Spinning...", color=BRAND_COLOR,
                                          description=slot_line(reels[:i] + [SPINNING_REEL] * (len(reels) - i)))
                                    for i in range(len(reels))], result)

    @app_commands.command(name="horse_race", description=f"Bet on a horse and watch the race live ({HORSE_PAYOUT}x if it wins).")
    @app_commands.describe(bet="The amount of coins you want to bet", horse="The horse you're backing")
    @app_commands.choices(horse=[app_commands.Choice(name=f"{i + 1}. {name}", value=i) for i, name in enumerate(HORSES)])
    async def horse_race(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], horse: int):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, math.ceil(HORSE_PAYOUT)):
            return
        ticks, winner = race()
        # paid before the animation so a failed edit can't eat a win
        won = winner == horse
        payout = int(bet * HORSE_PAYOUT) if won else 0
        await pay_out(self.bot.user.id, interaction.user.id, payout)
        title = f":horse_racing: {interaction.user.display_name} bet {bet} on {HORSES[horse]}"
        result = (f"**{HORSES[winner]}** wins! You won **{payout - bet}** coins :tada:" if won
                  else f"**{HORSES[winner]}** wins. {HORSES[horse]} let you down, you lost **{bet}** coins")
        await animate(interaction, [Embed(title=title, description=render_race(p), color=Color.blurple()) for p in ticks],
                      Embed(title=title, description=f"{render_race(ticks[-1], winner)}\n\n{result}",
                            color=Color.green() if won else Color.red()))

    @app_commands.command(name="life_war", description=f"Bet on red or blue in a Game of Life battle ({LIFE_PAYOUT}x if your colour wins).")
    @app_commands.describe(bet="The amount of coins you want to bet", colour="The side with more cells at the end wins")
    async def life_war(self, interaction: Interaction, bet: app_commands.Range[int, MIN_BET], colour: Literal["red", "blue"]):
        await interaction.response.defer()
        if not await place_bet(interaction, self.bot.user.id, bet, math.ceil(LIFE_PAYOUT)):
            return
        frames, winner = run_life_war()
        pick = RED if colour == "red" else BLUE
        if winner == EMPTY:
            payout, result = bet, "It's a draw, you got your bet back"
        elif winner == pick:
            payout = int(bet * LIFE_PAYOUT)
            result = f"**{colour.title()}** takes over! You won **{payout - bet}** coins :tada:"
        else:
            payout, result = 0, f"**{'Blue' if pick == RED else 'Red'}** wins. You lost **{bet}** coins"
        await pay_out(self.bot.user.id, interaction.user.id, payout)  # before the animation so a failed edit can't eat a win
        title = f":dna: {interaction.user.display_name} bet {bet} on {colour}"
        await animate(interaction, [Embed(title=title, description=render_life(g), color=Color.blurple()) for g in frames],
                      Embed(title=title, description=f"{render_life(frames[-1])}\n\n{result}",
                            color=Color.green() if payout > bet else Color.light_grey() if payout else Color.red()))

async def setup(bot):
    await bot.add_cog(Gambling(bot))
