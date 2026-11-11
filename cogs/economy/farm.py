from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, Embed, Color, User, Member

import time
from collections import Counter

from database import database
from utils.embeds import error_embed, success_embed
from utils.economy.farm import (CROPS, MAX_PLOTS, plot_cost, plant, water, harvest, progress_bar)
from utils.economy.items import get_item_by_id, RARITY_EMOJI


class Farm(commands.GroupCog, name="farm", description="Grow crops and sell the harvest", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="Look at a farm.")
    async def view(self, interaction: Interaction, user: User | Member | None = None):
        user = user or interaction.user
        user_data = await database.users.get_by_id(user.id)
        now = int(time.time())
        lines = []
        for i in range(user_data.plots):
            plot = user_data.farm.get(str(i))
            if plot is None:
                lines.append(f"`{i + 1}` :brown_square: empty")
                continue
            crop = CROPS[plot["crop"]]
            status = "**ready!**" if plot["ready_at"] <= now else f"ready <t:{plot['ready_at']}:R>"
            lines.append(f"`{i + 1}` {crop.emoji} {crop.name} {progress_bar(plot, now)} {status}"
                         + (" :droplet:" if plot["watered"] else ""))
        embed = Embed(title=f":seedling: {user.display_name}'s farm", color=Color.green(), description="\n".join(lines))
        crops = "\n".join(f"{c.emoji} **{c.name}**: seeds {c.seed_cost}, sells {c.sell}, grows in "
                          f"{c.grow_seconds // 60} min" + (f" (level {c.level}+)" if c.level else "")
                          for c in CROPS.values())
        embed.add_field(name="Crops", value=crops, inline=False)
        if user_data.plots < MAX_PLOTS:
            embed.set_footer(text=f"Next plot costs {plot_cost(user_data.plots)} coins (/farm buy_plot)")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="plant", description="Plant seeds in your empty plots.")
    @app_commands.describe(amount="How many plots to plant (Default: 1)")
    @app_commands.choices(crop=[app_commands.Choice(name=f"{c.emoji} {c.name} ({c.seed_cost} coins)", value=cid)
                                for cid, c in CROPS.items()])
    async def plant_(self, interaction: Interaction, crop: str, amount: app_commands.Range[int, 1, MAX_PLOTS] = 1):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        info = CROPS[crop]
        if user_data.level < info.level:
            await interaction.followup.send(embed=error_embed(f"You need level {info.level} to grow {info.name}"))
            return
        now = int(time.time())
        planted = []
        for _ in range(amount):
            if (index := plant(user_data.farm, user_data.plots, crop, now)) is None:
                break
            planted.append(index)
        if not planted:
            await interaction.followup.send(embed=error_embed("Your plots are all full, harvest first or buy more"))
            return
        user_data.wallet -= info.seed_cost * len(planted)
        # the plots must still be empty, so two plants at once can't overwrite each other
        expect = {f"farm.{i}": {"$exists": False} for i in planted}
        if not await database.users.update_by_id(user_data.id, user_data, expect=expect):
            await interaction.followup.send(embed=error_embed(
                f"You need {info.seed_cost * len(planted)} coins for the seeds (or the plot just got used)"))
            return
        await interaction.followup.send(embed=success_embed(
            f"Planted {len(planted)}× {info.emoji} {info.name}, ready <t:{now + info.grow_seconds}:R>."))

    @app_commands.command(name="water", description="Water your crops so they grow 25% faster.")
    async def water_(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if not (count := water(user_data.farm, int(time.time()))):
            await interaction.followup.send(embed=error_embed("Nothing needs watering"))
            return
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("Your crops changed meanwhile, try again"))
            return
        await interaction.followup.send(embed=success_embed(f":droplet: Watered {count} crop(s), they'll be ready sooner."))

    @app_commands.command(name="harvest", description="Harvest everything that's ready.")
    async def harvest_(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        items, expected = harvest(user_data.farm, int(time.time()))
        if not items:
            await interaction.followup.send(embed=error_embed("Nothing's ready yet, check `/farm view`"))
            return
        for item_id in items:
            user_data.inventory[item_id] = user_data.inventory.get(item_id, 0) + 1
        # only if these exact crops are still in the ground, so a double click can't harvest twice
        expect = {f"farm.{i}.ready_at": ready_at for i, ready_at in expected.items()}
        if not await database.users.update_by_id(user_data.id, user_data, expect=expect):
            await interaction.followup.send(embed=error_embed("Already harvested"))
            return
        lines = []
        for item_id, count in Counter(items).items():
            item = get_item_by_id(item_id)
            lines.append(f"{RARITY_EMOJI[item.rarity]} {count}× **{item.name}**" + (" :sparkles:" if item.rarity != "common" else ""))  # type: ignore[union-attr]
        value = sum(get_item_by_id(i).sell or 0 for i in items)  # type: ignore[union-attr]
        await interaction.followup.send(embed=success_embed(
            "You harvested:\n" + "\n".join(lines) + f"\nWorth {value} coins, sell with `/shop sell`."))

    @app_commands.command(name="buy_plot", description="Buy another plot of land.")
    async def buy_plot(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.plots >= MAX_PLOTS:
            await interaction.followup.send(embed=error_embed(f"You already have the most plots ({MAX_PLOTS})"))
            return
        cost = plot_cost(user_data.plots)
        user_data.wallet -= cost
        user_data.plots += 1
        # the plot count must still match, so two buys can't both get the same plot price
        if not await database.users.update_by_id(user_data.id, user_data, expect={"plots": user_data.plots - 1}):
            await interaction.followup.send(embed=error_embed(f"The next plot costs {cost} coins"))
            return
        await interaction.followup.send(embed=success_embed(f":brown_square: You bought plot {user_data.plots} for {cost} coins."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Farm(bot))
