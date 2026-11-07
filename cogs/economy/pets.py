from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, Interaction, Embed, Color, User, Member

import time

from database import database, Pet
from config import config
from utils.embeds import error_embed, success_embed
from utils.economy.economy import PETS, PET_FOOD_COST, PET_FULL_FOR, pet_is_fed
from views.portal import ConfirmView
from utils.economy.pet_fights import MAX_BET, fighter, fight, health_bar, level_for

import asyncio
from discord import ButtonStyle, Message
from discord.ui import View, Button, button

FIGHT_COOLDOWN = config.pets.fight_cooldown_seconds
CHALLENGE_SECONDS = config.pets.challenge_seconds
# discord rate limits message edits, about one a second is safe
FRAME_SECONDS = 1.2


class Pets(commands.GroupCog, name="pet", description="Pets boost the coins you earn while they're fed", group_extras={"category": ECONOMY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="adopt", description="Adopt a pet.")
    @app_commands.choices(kind=[app_commands.Choice(name=f"{p.emoji} {name} ({p.cost} coins, +{int(p.bonus * 100)}%)", value=name)
                                for name, p in PETS.items()])
    async def adopt(self, interaction: Interaction, kind: str, name: app_commands.Range[str, 1, 32]):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.pet is not None:
            await interaction.followup.send(embed=error_embed(f"You already have {user_data.pet.name}, release them first"))
            return
        pet_type = PETS[kind]
        user_data.wallet -= pet_type.cost
        user_data.pet = Pet(type=kind, name=name, fed_at=int(time.time()))
        if not await database.users.update_by_id(user_data.id, user_data, expect={"pet": None}):
            await interaction.followup.send(embed=error_embed(f"A {kind} costs {pet_type.cost} coins"))
            return
        await interaction.followup.send(embed=success_embed(
            f"You adopted {pet_type.emoji} **{name}**! Keep them fed for +{int(pet_type.bonus * 100)}% coins."))

    @app_commands.command(name="feed", description=f"Feed your pet ({PET_FOOD_COST} coins).")
    async def feed(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.pet is None:
            await interaction.followup.send(embed=error_embed("You don't have a pet, `/pet adopt` one"))
            return
        user_data.wallet -= PET_FOOD_COST
        user_data.pet = user_data.pet.model_copy(update={"fed_at": int(time.time())})
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed(f"Pet food costs {PET_FOOD_COST} coins"))
            return
        await interaction.followup.send(embed=success_embed(f"{PETS[user_data.pet.type].emoji} **{user_data.pet.name}** is full and happy!"))

    @app_commands.command(name="view", description="Check on a pet.")
    async def view(self, interaction: Interaction, user: User | Member | None = None):
        user = user or interaction.user
        user_data = await database.users.get_by_id(user.id)
        pet = user_data.pet
        if pet is None:
            await interaction.response.send_message(embed=error_embed(f"{user.name} doesn't have a pet"))
            return
        pet_type = PETS[pet.type]
        fed = pet_is_fed(pet.fed_at, int(time.time()))
        await interaction.response.send_message(embed=Embed(
            title=f"{pet_type.emoji} {pet.name}", color=Color.green() if fed else Color.orange(),
            description=f"A level {level_for(pet.wins)} {pet.type} owned by {user.mention}\n"
                        + (f"Fed, giving +{int(pet_type.bonus * 100)}% coins until <t:{pet.fed_at + PET_FULL_FOR}:R>" if fed
                           else "Hungry! No bonus until fed with `/pet feed`")
                        + f"\nFights: {pet.wins} won, {pet.losses} lost"))

    @app_commands.command(name="rename", description="Rename your pet.")
    async def rename(self, interaction: Interaction, name: app_commands.Range[str, 1, 32]):
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.pet is None:
            await interaction.response.send_message(embed=error_embed("You don't have a pet"))
            return
        user_data.pet = user_data.pet.model_copy(update={"name": name})
        await database.users.update_by_id(user_data.id, user_data)
        await interaction.response.send_message(embed=success_embed(f"Your pet is now called **{name}**"))

    @app_commands.command(name="release", description="Release your pet (no refund).")
    async def release(self, interaction: Interaction):
        await interaction.response.defer()
        user_data = await database.users.get_by_id(interaction.user.id)
        if user_data.pet is None:
            await interaction.followup.send(embed=error_embed("You don't have a pet"))
            return
        view = ConfirmView(interaction.user.id, "Release")
        await interaction.followup.send(embed=error_embed(f"Release **{user_data.pet.name}**? You won't get any coins back."), view=view)
        await view.wait()
        if not view.confirmed:
            return
        name = user_data.pet.name
        user_data.pet = None
        await database.users.update_by_id(user_data.id, user_data)
        await interaction.followup.send(embed=success_embed(f"{name} waves goodbye 👋"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Pets(bot))
