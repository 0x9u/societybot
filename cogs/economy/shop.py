from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction

from views import PaginationView, Page, PageGenerator

from database import database
from utils.economy.items import ITEMS, Item, get_item_by_name, item_autocomplete
from utils.embeds import error_embed, success_embed


class ItemTransformer(app_commands.Transformer):
    async def transform(self, _interaction: Interaction, item: str) -> Item:
        item_data: Item | None
        if item.startswith("#"):
            item_index = int(item[1:]) - 1 if item[1:].isdecimal() else -1

            if not (0 <= item_index < len(ITEMS)):
                raise commands.BadArgument("no item at that number")

            item_data = ITEMS[item_index]
        else:
            if not (item_data := get_item_by_name(item)):
                raise commands.BadArgument("no item called that")

        return item_data

    async def autocomplete(self, interaction: Interaction, value: str) -> list[app_commands.Choice[str]]:  # type: ignore[override]
        return await item_autocomplete(interaction, value)


class Shop(commands.GroupCog, name="shop", description="buy and sell stuff", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="see what's in the shop")
    async def view(self, interaction: Interaction):
        await interaction.response.defer()

        async def page_generator() -> PageGenerator:
            for i, item in enumerate(ITEMS):
                if not item.buyable:
                    continue
                yield Page(
                    name=f"#{i + 1} {item.name}",
                    value=f"{item.cost} coins, level {item.level_requirement}+\n"
                    f"{item.description}"
                )
                
        view = await PaginationView.create(
            interaction, page_generator(), title="Shop", description="stuff you can buy")
        await view.wait()

    @app_commands.command(name="buy", description="buy an item by number (e.g. #1) or name (e.g. milk)")
    @app_commands.describe(item="item name or #number", amount="how many")
    async def buy(self, interaction: Interaction, 
                  item: app_commands.Transform[Item, ItemTransformer], amount: app_commands.Range[int, 1, 100] = 1):
        assert self.bot.user is not None
        await interaction.response.defer()

        item_data: Item = item

        user_data = await database.users.get_by_id(interaction.user.id)

        if not item_data.buyable:
            await interaction.followup.send(embed=error_embed("can't buy this, go find it with fish/hunt/dig"))
            return

        if user_data.level < item_data.level_requirement:
            await interaction.followup.send(
                embed=error_embed(f"you need level {item_data.level_requirement} to buy this"))
            return

        if user_data.wallet < item_data.cost * amount:
            await interaction.followup.send(embed=error_embed("not enough coins for that"))
            return

        user_data.wallet -= item_data.cost * amount

        bot_data = await database.users.get_by_id(self.bot.user.id)

        bot_data.wallet += item_data.cost * amount

        user_data.inventory[item_data.id] = user_data.inventory.get(
            item_data.id, 0) + amount

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("not enough coins for that"))
            return
        await database.users.update_by_id(bot_data.id, bot_data)

        await interaction.followup.send(
            embed=success_embed(f"bought {amount}x {item.name} for {item_data.cost * amount} coins"))

    @app_commands.command(name="sell", description="sell an item by number (e.g. #1) or name (e.g. milk)")
    @app_commands.describe(item="item name or #number", amount="how many")
    async def sell(self, interaction: Interaction, 
                   item: app_commands.Transform[Item, ItemTransformer], amount: app_commands.Range[int, 1] = 1):
        assert self.bot.user is not None
        await interaction.response.defer()

        item_data: Item = item

        if item_data.sell is None:
            await interaction.followup.send(embed=error_embed("can't sell that"))
            return

        user_data = await database.users.get_by_id(interaction.user.id)
        bot_data = await database.users.get_by_id(self.bot.user.id)

        if bot_data.wallet < item_data.sell * amount:
            await interaction.followup.send(
                embed=error_embed("the shop is broke rn, can't buy that"))
            return

        inventory_amount = user_data.inventory.get(item_data.id, 0)
        if inventory_amount < amount:
            await interaction.followup.send(
                embed=error_embed(
                    f"you only have {inventory_amount} of those")
            )
            return

        user_data.wallet += item_data.sell * amount
        bot_data.wallet -= item_data.sell * amount

        user_data.inventory[item_data.id] = user_data.inventory.get(
            item_data.id, 0) - amount

        if user_data.inventory[item_data.id] <= 0:
            del user_data.inventory[item_data.id]

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("you don't have enough of those"))
            return
        # balance checked above, but a concurrent sale may still push the house below zero
        await database.users.update_by_id(bot_data.id, bot_data, guard=False)

        await interaction.followup.send(
            embed=success_embed(f"sold {amount}x {item.name} for {item_data.sell * amount} coins"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Shop(bot))
