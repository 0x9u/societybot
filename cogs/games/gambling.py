from database import database
from utils.embeds import BRAND_COLOR, error_embed, success_embed, fail_embed
from utils.economy.economy import MIN_BET, MAX_SLOT_MULTIPLIER, spin, slots_payout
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


class Gambling(commands.GroupCog, name="gambling", description="Gambling commands (pls dont gamble too much)", group_extras={"category": GAMES}):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="blackjack", description="Play a game of blackjack")
    @app_commands.describe(bet="The amount of coins you want to bet")
    async def blackjack(self, interaction: Interaction, bet: int):
        await interaction.response.defer()
        await BlackJackView.create(self.bot.user.id, interaction, bet)

    async def place_bet(self, interaction: Interaction, bet: int, max_multiplier: int) -> bool:
        # bet goes to the house first, so the house can always pay out what it promised
        if bet < MIN_BET:
            await interaction.followup.send(embed=error_embed(f"You must bet at least {MIN_BET} coins"))
            return False
        user_data = await database.users.get_by_id(interaction.user.id)
        bot_data = await database.users.get_by_id(self.bot.user.id)
        # the bet itself goes to the house, so it only has to find the rest of the top payout
        max_bet = bot_data.wallet // (max_multiplier - 1)
        if bet > max_bet:
            await interaction.followup.send(embed=error_embed(
                f"The house can only cover bets up to {max_bet:,} right now." if max_bet >= MIN_BET
                else "The house is out of coins right now."))
            return False
        user_data.wallet -= bet
        bot_data.wallet += bet
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("You don't have enough coins to bet"))
            return False
        await database.users.update_by_id(bot_data.id, bot_data)
        return True

    async def pay_out(self, user_id: int, coins: int):
        if coins <= 0:
            return
        bot_data = await database.users.get_by_id(self.bot.user.id)
        user_data = await database.users.get_by_id(user_id)
        bot_data.wallet -= coins
        user_data.wallet += coins
        # the house still pays out if concurrent games drained it
        await database.users.update_by_id(bot_data.id, bot_data, guard=False)
        await database.users.update_by_id(user_data.id, user_data)

    @app_commands.command(name="coinflip", description="Flip a coin, double or nothing.")
    @app_commands.describe(bet="The amount of coins you want to bet", side="Heads or tails")
    async def coinflip(self, interaction: Interaction, bet: int, side: Literal["heads", "tails"]):
        await interaction.response.defer()
        if not await self.place_bet(interaction, bet, 2):
            return
        result = random.choice(["heads", "tails"])
        if result == side:
            await self.pay_out(interaction.user.id, 2 * bet)
            await interaction.followup.send(embed=success_embed(f"It's **{result}**! You won **{bet}** coins :coin:"))
        else:
            await interaction.followup.send(embed=fail_embed(f"It's **{result}**. You lost **{bet}** coins :skull:"))

    @app_commands.command(name="slots", description="Spin the slot machine.")
    @app_commands.describe(bet="The amount of coins you want to bet")
    async def slots(self, interaction: Interaction, bet: int):
        await interaction.response.defer()
        if not await self.place_bet(interaction, bet, MAX_SLOT_MULTIPLIER):
            return
        reels = spin()
        payout = slots_payout(reels, bet)
        await self.pay_out(interaction.user.id, payout)
        line = slot_line(reels)
        if payout > bet:
            result = success_embed(f"{line}\nYou won **{payout - bet}** coins! :slot_machine:")
        elif payout == bet:
            result = success_embed(f"{line}\nTwo of a kind, you got your bet back")
        else:
            result = fail_embed(f"{line}\nYou lost **{bet}** coins")

        def spinning(stopped: int) -> Embed:
            shown = reels[:stopped] + [SPINNING_REEL] * (len(reels) - stopped)
            return Embed(title="🎰 Spinning...", description=slot_line(shown), color=BRAND_COLOR)

        # the coins have already moved, so a failed edit must still show how it ended
        message = await interaction.followup.send(embed=spinning(0), wait=True)
        try:
            for stopped in range(1, len(reels)):
                await asyncio.sleep(FRAME_SECONDS)
                await message.edit(embed=spinning(stopped))
            await asyncio.sleep(FRAME_SECONDS)
            await message.edit(embed=result)
        except HTTPException:
            await interaction.followup.send(embed=result)

    @app_commands.command(name="horse_race", description=f"Bet on a horse and watch the race live ({HORSE_PAYOUT}x if it wins).")
    @app_commands.describe(bet="The amount of coins you want to bet", horse="The horse you're backing")
    @app_commands.choices(horse=[app_commands.Choice(name=f"{i + 1}. {name}", value=i) for i, name in enumerate(HORSES)])
    async def horse_race(self, interaction: Interaction, bet: int, horse: int):
        await interaction.response.defer()
        if not await self.place_bet(interaction, bet, math.ceil(HORSE_PAYOUT)):
            return
        ticks, winner = race()
        # paid before the animation so a failed edit can't eat a win
        won = winner == horse
        payout = int(bet * HORSE_PAYOUT) if won else 0
        await self.pay_out(interaction.user.id, payout)
        title = f":horse_racing: {interaction.user.display_name} bet {bet} on {HORSES[horse]}"
        message = await interaction.followup.send(embed=Embed(title=title, description=render_race(ticks[0]),
                                                              color=Color.blurple()), wait=True)
        for positions in ticks[1:]:
            await asyncio.sleep(FRAME_SECONDS)
            await message.edit(embed=Embed(title=title, description=render_race(positions), color=Color.blurple()))

        result = (f"**{HORSES[winner]}** wins! You won **{payout - bet}** coins :tada:" if won
                  else f"**{HORSES[winner]}** wins. {HORSES[horse]} let you down, you lost **{bet}** coins")
        await message.edit(embed=Embed(title=title, description=f"{render_race(ticks[-1], winner)}\n\n{result}",
                                       color=Color.green() if won else Color.red()))

    @app_commands.command(name="life_war", description=f"Bet on red or blue in a Game of Life battle ({LIFE_PAYOUT}x if your colour wins).")
    @app_commands.describe(bet="The amount of coins you want to bet", colour="The side with more cells at the end wins")
    async def life_war(self, interaction: Interaction, bet: int, colour: Literal["red", "blue"]):
        await interaction.response.defer()
        if not await self.place_bet(interaction, bet, math.ceil(LIFE_PAYOUT)):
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
        await self.pay_out(interaction.user.id, payout)  # before the animation so a failed edit can't eat a win
        title = f":dna: {interaction.user.display_name} bet {bet} on {colour}"
        message = await interaction.followup.send(embed=Embed(title=title, description=render_life(frames[0]),
                                                              color=Color.blurple()), wait=True)
        for grid in frames[1:]:
            await asyncio.sleep(FRAME_SECONDS)
            await message.edit(embed=Embed(title=title, description=render_life(grid), color=Color.blurple()))

        await message.edit(embed=Embed(title=title, description=f"{render_life(frames[-1])}\n\n{result}",
                                       color=Color.green() if payout > bet else Color.light_grey() if payout else Color.red()))

async def setup(bot):
    await bot.add_cog(Gambling(bot))
