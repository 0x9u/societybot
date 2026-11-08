from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction
from database import database
from views import PaginationView, Page, PageGenerator

class Leaderboard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="leaderboard", description="Display the word count leaderboard", extras={"category": ECONOMY})
    async def leaderboard(self, interaction: Interaction):
        await interaction.response.defer()

        count_data = await database.users.sort_by_word_count()
                
        async def page_generator() -> PageGenerator:
            for rank, user in enumerate(count_data):
                user_avatar = await self.bot.fetch_user(user.id)
                yield Page(
                    f"{rank + 1} {user_avatar.name}",
                    f"{user.word_count} words"
                )

        view = await PaginationView.create(
            interaction, page_generator(), title="Leaderboard", description="Leaderboard by word count")
        await view.wait()
        
async def setup(bot: commands.Bot):
    await bot.add_cog(Leaderboard(bot))
