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
                raise commands.BadArgument("Invalid item index")

            item_data = ITEMS[item_index]
        else:
            if not (item_data := get_item_by_name(item)):
                raise commands.BadArgument("Invalid item name")

        return item_data

    async def autocomplete(self, interaction: Interaction, value: str) -> list[app_commands.Choice[str]]:  # type: ignore[override]
        return await item_autocomplete(interaction, value)


class Shop(commands.GroupCog, name="shop", description="Shop commands", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="View the shop")
    async def view(self, interaction: Interaction):
        await interaction.response.defer()

        async def page_generator() -> PageGenerator:
            for i, item in enumerate(ITEMS):
                if not item.buyable:
                    continue
                yield Page(
                    name=f"#{i + 1} {item.name}",
                    value=f"Cost: {item.cost}\n"
                    f"Level Requirement: {item.level_requirement}\n"
                    f"Description: {item.description}"
                )
                
        view = await PaginationView.create(
            interaction, page_generator(), title="Shop", description="Shop items")
        await view.wait()

    @app_commands.command(name="buy", description="Buy an item from the shop, use the item's index, e.g. #1, or name, e.g. milk")
    @app_commands.describe(item="item name or index", amount="The amount of items you want to buy")
    async def buy(self, interaction: Interaction, 
                  item: app_commands.Transform[Item, ItemTransformer], amount: int = 1):
        assert self.bot.user is not None
        await interaction.response.defer()

        item_data: Item = item

        user_data = await database.users.get_by_id(interaction.user.id)

        if amount < 1:
            await interaction.followup.send(embed=error_embed("You must buy 1 or more items"))
            return

        if not item_data.buyable:
            await interaction.followup.send(embed=error_embed("You can't buy this, go find it with fish/hunt/dig"))
            return

        if user_data.level < item_data.level_requirement:
            await interaction.followup.send(
                embed=error_embed(f"You need to be level {item_data.level_requirement} to buy this item"))
            return

        if user_data.wallet < item_data.cost * amount:
            await interaction.followup.send(embed=error_embed("You don't have enough money to buy this item"))
            return

        user_data.wallet -= item_data.cost * amount

        bot_data = await database.users.get_by_id(self.bot.user.id)

        bot_data.wallet += item_data.cost * amount

        user_data.inventory[item_data.id] = user_data.inventory.get(
            item_data.id, 0) + amount

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("You don't have enough money to buy this item"))
            return
        await database.users.update_by_id(bot_data.id, bot_data)

        await interaction.followup.send(
            embed=success_embed(f"You bought {amount} {item.name} for {item_data.cost * amount} coins"))

    @app_commands.command(name="sell", description="Sell an item to the shop, use the item's index, e.g. #1, or name, e.g. milk")
    @app_commands.describe(item="item name or index", amount="The amount of items you want to sell")
    async def sell(self, interaction: Interaction, 
                   item: app_commands.Transform[Item, ItemTransformer], amount: int = 1):
        assert self.bot.user is not None
        await interaction.response.defer()

        item_data: Item = item

        if item_data.sell is None:
            await interaction.followup.send(embed=error_embed("You cannot sell this item"))
            return

        if amount < 1:
            await interaction.followup.send(embed=error_embed("You must sell 1 or more items"))
            return

        user_data = await database.users.get_by_id(interaction.user.id)
        bot_data = await database.users.get_by_id(self.bot.user.id)

        if bot_data.wallet < item_data.sell * amount:
            await interaction.followup.send(
                embed=error_embed("The shop doesn't have enough money to buy this item"))
            return

        inventory_amount = user_data.inventory.get(item_data.id, 0)
        if inventory_amount < amount:
            await interaction.followup.send(
                embed=error_embed(
                    f"You don't have enough of this item to sell (you only have {inventory_amount})")
            )
            return

        user_data.wallet += item_data.sell * amount
        bot_data.wallet -= item_data.sell * amount

        user_data.inventory[item_data.id] = user_data.inventory.get(
            item_data.id, 0) - amount

        if user_data.inventory[item_data.id] <= 0:
            del user_data.inventory[item_data.id]

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("You don't have enough of this item to sell"))
            return
        # balance was checked above, a concurrent sale may still push the house below zero
        await database.users.update_by_id(bot_data.id, bot_data, guard=False)

        await interaction.followup.send(
            embed=success_embed(f"You sold {amount} {item.name} for {item_data.sell * amount} coins"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Shop(bot))
