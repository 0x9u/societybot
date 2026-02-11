from discord.ext import commands
from discord import app_commands, Interaction, User, Embed, Color
from database import database

class Currency(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="balance", description="Display the wallet and bank balance of the user.")
    async def balance(self, interaction: Interaction, user: User = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        embed = Embed(
            title="Balance",
            description=f"{user.name}, you have {user_data.wallet} coins in your wallet and {user_data.bank} coins in the bank.",
            color=Color.blue(),
        )
        embed.set_author(name=user.name, icon_url=user.display_avatar.url)
        
        await interaction.followup.send(embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(Currency(bot))
