from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, User, Member, Embed

from database import database

class Profile(commands.Cog):
    def __init__(self, bot : commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="profile", description="Display the user's profile.", extras={"category": ECONOMY})
    async def profile(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user
        
        user_data = await database.users.get_by_id(user.id)

        embed = Embed(title="Profile")
        embed.set_author(name=user.name, icon_url=user.display_avatar.url)

        embed.add_field(name="Money", 
                        value=f"Wallet: {user_data.wallet}\n"
                        f"Bank: {user_data.bank}", inline=True)
        embed.add_field(name="Experience", 
                        value=f"Level: {user_data.level}"
                        f" ({user_data.current_xp}/{user_data.xp_to_next_level})", inline=True)
        embed.add_field(name="Word Count",
                        value=f"{user_data.word_count}", inline=True)

        await interaction.followup.send(embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(Profile(bot))
