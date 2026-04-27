from discord import app_commands, Interaction
from discord.ext import commands

from views import BlackJackView

class Gambling(commands.GroupCog, name="gambling", description="Gambling commands (pls dont gamble too much)"):
    def __init__(self, bot):
        self.bot = bot
    
    @app_commands.command(name="blackjack", description="Play a game of blackjack")
    @app_commands.describe(bet="The amount of coins you want to bet")
    async def blackjack(self, interaction: Interaction, bet: int):
        await interaction.response.defer()
        await BlackJackView.create(self.bot.user.id, interaction, bet)

async def setup(bot):
    await bot.add_cog(Gambling(bot))
