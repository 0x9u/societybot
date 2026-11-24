from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, User, Member, Embed, Color

from database import database

from utils.economy.items import TYCOONS
from utils.embeds import success_embed, fail_embed, error_embed

import time


class Tycoon(commands.GroupCog, name="tycoon", description="passive coin tycoons", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="look at your tycoons (or someone else's)")
    @app_commands.describe(user="whose tycoons")
    async def view(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        embed = Embed(
            title="Tycoons",
            color=Color.pink(),
        )

        tycoon_ids = user_data.tycoon.keys()
        
        if len(tycoon_ids) == 0:
            await interaction.followup.send(embed=error_embed("you don't have any tycoons" if user == interaction.user else f"{user.name} doesn't have any tycoons"))
            return

        current_timestamp = int(time.time())

        for i, tycoon in enumerate(TYCOONS):
            tycoon_id = str(i)
            
            if tycoon_id not in tycoon_ids:
                continue

            quantity = user_data.tycoon[tycoon_id]
            description = f"{tycoon.coins}x{quantity} = {tycoon.coins*quantity}" \
                + f" coins per {tycoon.rate // 60} min"

            next_collect = user_data.tycoon_next_collect.get(tycoon_id, 0)

            if next_collect <= current_timestamp:
                description += " (ready)"

            embed.add_field(name=tycoon.name, value=description)

        embed.set_author(name=user.name, icon_url=user.display_avatar.url)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="collect", description="collect your tycoon coins")
    async def collect(self, interaction: Interaction):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        tycoon_ids = user_data.tycoon.keys()

        if len(tycoon_ids) == 0:
            await interaction.followup.send(embed=error_embed("you don't have any tycoons"))
            return

        coins_collected = 0

        current_timestamp = int(time.time())

        min_waiting_time: int | float = float("inf")
        # todo: figure out xp collection for tycoon

        for i, tycoon in enumerate(TYCOONS):
            tycoon_id = str(i)
            
            if tycoon_id not in tycoon_ids:
                continue

            quantity = user_data.tycoon[tycoon_id]
            next_collect = user_data.tycoon_next_collect.get(tycoon_id, 0)

            # collectable once next collect time passed
            if next_collect <= current_timestamp:
                coins_collected += quantity * tycoon.coins
                user_data.tycoon_next_collect[tycoon_id] = current_timestamp + tycoon.rate
            else:
                min_waiting_time = min(min_waiting_time, next_collect - current_timestamp)

        if coins_collected > 0:
            user_data.wallet += coins_collected
            # keyed write only lands if nothing collected since we read, so two collects cant both pay
            if not await database.users.update_by_id(user_data.id, user_data):
                await interaction.followup.send(embed=error_embed("you just collected, wait a bit"))
                return
            await interaction.followup.send(embed=success_embed(f"collected {coins_collected} coins"))
        else:
            await interaction.followup.send(
                embed=fail_embed("nothing to collect yet"
                                 f" (next one <t:{int(current_timestamp + min_waiting_time)}:R>)"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Tycoon(bot))
