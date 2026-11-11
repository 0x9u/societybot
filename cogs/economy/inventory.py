from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, User, Member

from database import database

from utils.embeds import error_embed, success_embed
from utils.economy.items import get_item_by_id, get_item_by_name, Item, RARITY_EMOJI, item_autocomplete

from views import PaginationView, PageGenerator, Page

class Inventory(commands.GroupCog, name="inventory", description="Inventory commands", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="view", description="View someone's or your own inventory")
    @app_commands.describe(user="The user whose inventory you want to view.")
    async def view(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        sorted_item_ids = sorted(user_data.inventory.keys(),
                                 key=lambda item_id: user_data.inventory[item_id], reverse=True)
        async def page_generator() -> PageGenerator:
            for i, item_id in enumerate(sorted_item_ids):
                item = get_item_by_id(item_id)
                if item is None:
                    continue
                quantity = user_data.inventory[item_id]

                yield Page(name=f"#{i + 1} {RARITY_EMOJI[item.rarity]} {item.name}",
                           value=f"Quantity: {quantity}" + ("" if item.buyable else f" ({item.rarity}, sells for {item.sell})"))

        view = await PaginationView.create(
            interaction, page_generator(), title="Inventory", description="Your inventory" if user == interaction.user else f"{user.name}'s inventory")
        await view.wait()
    
    @app_commands.command(name="use", description="Use an item from your inventory")
    @app_commands.describe(item="The item you want to use.")
    @app_commands.autocomplete(item=item_autocomplete)
    async def use(self, interaction: Interaction, item: str, amount: app_commands.Range[int, 1] = 1):
        await interaction.response.defer()
        
        user_data = await database.users.get_by_id(interaction.user.id)
        
        sorted_item_ids = sorted(user_data.inventory.keys(),
                                 key=lambda item_id: user_data.inventory[item_id], reverse=True)
        
        item_id : str
        item_data : Item | None
        if item.startswith("#"):
            item_index = int(item[1:]) - 1 if item[1:].isdecimal() else -1

            if not (0 <= item_index < len(sorted_item_ids)):
                await interaction.followup.send(embed=error_embed("Invalid item index"))
                return
            
            item_id = sorted_item_ids[item_index]
            if not (item_data := get_item_by_id(item_id)):  # an id no longer in ITEMS
                await interaction.followup.send(embed=error_embed("Invalid item index"))
                return
        else:
            if not (item_data := get_item_by_name(item)):
                await interaction.followup.send(embed=error_embed("Invalid item name"))
                return
            
            item_id = item_data.id

        if type(item_data).on_use is Item.on_use:
            await interaction.followup.send(embed=error_embed(f"{item_data.name} can't be used, it works from your inventory"))
            return

        quantity = user_data.inventory.get(item_id, 0)

        if quantity < amount:
            await interaction.followup.send(embed=error_embed("You don't have enough of this item"))
            return

        user_data.inventory[item_id] -= amount
        if user_data.inventory[item_id] <= 0:
            del user_data.inventory[item_id]

        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("You don't have enough of this item"))
            return
        await item_data.on_use(interaction, amount)
        
        await interaction.followup.send(embed=success_embed(f"You used {amount} of {item_data.name}"))
        

async def setup(bot: commands.Bot):
    await bot.add_cog(Inventory(bot))
