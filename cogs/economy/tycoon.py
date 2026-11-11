from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, User, Member, Embed, Color

from database import database

from utils.economy.items import TYCOONS
from utils.embeds import success_embed, fail_embed, error_embed

import humanize
import time


class Tycoon(commands.GroupCog, name="tycoon", description="Tycoon commands", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="View the tycoon.")
    @app_commands.describe(user="The user whose tycoon you want to view.")
    async def view(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        embed = Embed(
            title="Tycoon",
            color=Color.pink(),
        )

        tycoon_ids = user_data.tycoon.keys()
        
        if len(tycoon_ids) == 0:
            await interaction.followup.send(embed=error_embed("You have no tycoons" if user == interaction.user else f"{user.name} has no tycoons"))
            return

        current_timestamp = int(time.time())

        for i, tycoon in enumerate(TYCOONS):
            tycoon_id = str(i)
            
            if tycoon_id not in tycoon_ids:
                continue

            quantity = user_data.tycoon[tycoon_id]
            description = f"Rate: {tycoon.coins}x{quantity}={tycoon.coins*quantity}" \
                + f" coins per {humanize.naturaldelta(tycoon.rate)}"

            next_collect = user_data.tycoon_next_collect.get(tycoon_id, 0)

            if next_collect <= current_timestamp:
                description += " (READY TO COLLECT)"

            embed.add_field(name=tycoon.name, value=description)

        embed.set_author(name=user.name, icon_url=user.display_avatar.url)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="collect", description="Collect from the tycoon.")
    async def collect(self, interaction: Interaction):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        tycoon_ids = user_data.tycoon.keys()

        if len(tycoon_ids) == 0:
            await interaction.followup.send(embed=error_embed("You have no tycoons"))
            return

        coins_collected = 0

        current_timestamp = int(time.time())

        min_waiting_time: int | float = float("inf")
        # todo: figure out xp collection for tycoon

        collected: list[str] = []
        for i, tycoon in enumerate(TYCOONS):
            tycoon_id = str(i)
            
            if tycoon_id not in tycoon_ids:
                continue

            quantity = user_data.tycoon[tycoon_id]
            next_collect = user_data.tycoon_next_collect.get(tycoon_id, 0)

            # collectable once the next collect time has passed
            if next_collect <= current_timestamp:
                coins_collected += quantity * tycoon.coins
                collected.append(tycoon_id)
                user_data.tycoon_next_collect[tycoon_id] = current_timestamp + tycoon.rate
            else:
                min_waiting_time = min(min_waiting_time, next_collect - current_timestamp)

        if coins_collected > 0:
            user_data.wallet += coins_collected
            # only pay if nothing was collected since we read, so two collects at once can't both pay
            expect = {f"tycoon_next_collect.{tycoon_id}": {"$not": {"$gt": current_timestamp}}
                      for tycoon_id in collected}
            if not await database.users.update_by_id(user_data.id, user_data, expect=expect):
                await interaction.followup.send(embed=error_embed("You just collected, wait a bit"))
                return
            await interaction.followup.send(embed=success_embed(f"You collected {coins_collected} coins"))
        else:
            await interaction.followup.send(
                embed=fail_embed("You collected no coins"
                                 f" (wait at least {humanize.naturaldelta(min_waiting_time)})"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Tycoon(bot))
