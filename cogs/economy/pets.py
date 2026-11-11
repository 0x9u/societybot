from discord.ext import commands
from utils.categories import ECONOMY
from discord import app_commands, HTTPException, Interaction, Embed, Color, User, Member

import asyncio
import time

from database import database, Pet
from utils.embeds import error_embed, success_embed
from utils.economy.economy import PETS, PET_FOOD_COST, PET_FULL_FOR, pet_is_fed
from views.portal import ConfirmView
from utils.economy.house import credit
from utils.economy.pet_fights import MAX_BET, fight, fighter, health_bar, level_for
from config import config

FIGHT_COOLDOWN = config.pets.fight_cooldown_seconds
CHALLENGE_SECONDS = config.pets.challenge_seconds
FIGHT_EDITS = 8  # frames shown while it plays out, the rest are skipped to stay under Discord's edit rate limit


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

    @app_commands.command(name="fight", description="Fight someone's pet, the winner takes both bets.")
    @app_commands.describe(opponent="Whose pet to fight", bet=f"Coins each of you puts in (Default: 0, max {MAX_BET:,})")
    async def fight_(self, interaction: Interaction, opponent: User | Member,
                     bet: app_commands.Range[int, 0, MAX_BET] = 0):
        await interaction.response.defer()
        if opponent.id == interaction.user.id or opponent.bot:
            await interaction.followup.send(embed=error_embed("Pick someone else to fight."))
            return
        me, them = await database.users.get_by_id(interaction.user.id), await database.users.get_by_id(opponent.id)
        if me.pet is None or them.pet is None:
            await interaction.followup.send(embed=error_embed(
                "You don't have a pet, `/pet adopt` one" if me.pet is None else f"{opponent.name} doesn't have a pet"))
            return
        if me.wallet < bet:
            await interaction.followup.send(embed=error_embed(f"You don't have {bet:,} coins"))
            return
        now = int(time.time())
        if await database.users.claim_cooldown(me.id, "pet_fight", FIGHT_COOLDOWN, now) is None:
            await interaction.followup.send(embed=error_embed(
                f"{me.pet.name} is resting, try again <t:{me.cooldowns.get('pet_fight', now)}:R>."))
            return

        view = ConfirmView(opponent.id, "Fight", timeout=CHALLENGE_SECONDS)
        view.cancel.label = "Decline"
        stakes = f" for **{bet:,}** coins each" if bet else ""
        message = await interaction.followup.send(content=opponent.mention, embed=Embed(
            title="Pet fight", color=Color.orange(),
            description=f"{interaction.user.mention}'s **{me.pet.name}** challenges {opponent.mention}'s "
                        f"**{them.pet.name}**{stakes}. Expires <t:{now + CHALLENGE_SECONDS}:R>."), view=view, wait=True)
        await view.wait()
        if not view.confirmed:
            await message.edit(content=None, embed=error_embed(f"{opponent.name} didn't accept the fight."), view=None)
            return

        # both stakes are held before the fight, so neither side can spend them meanwhile
        if not await self.take(me.id, bet):
            await message.edit(content=None, embed=error_embed(f"{interaction.user.name} can't cover the bet anymore."), view=None)
            return
        if not await self.take(opponent.id, bet):
            await credit(me.id, bet)
            await message.edit(content=None, embed=error_embed(f"{opponent.name} can't cover the bet."), view=None)
            return
        me, them = await database.users.get_by_id(me.id), await database.users.get_by_id(opponent.id)
        if me.pet is None or them.pet is None:  # released while the challenge was open
            await credit(me.id, bet)
            await credit(opponent.id, bet)
            await message.edit(content=None, embed=error_embed("A pet left before the fight, bets refunded."), view=None)
            return

        now = int(time.time())
        a = fighter(me.pet.name, me.pet.type, me.pet.wins, pet_is_fed(me.pet.fed_at, now))
        b = fighter(them.pet.name, them.pet.type, them.pet.wins, pet_is_fed(them.pet.fed_at, now))
        frames, winner = fight(a, b)
        # paid before the animation, so a deleted message or restart can't lose the stakes
        winner_id, loser_id = (me.id, opponent.id) if winner == 0 else (opponent.id, me.id)
        await credit(winner_id, 2 * bet)
        await database.users.record_fight(winner_id, loser_id)
        step = max(1, len(frames) // FIGHT_EDITS)
        for i in [*range(0, len(frames) - 1, step), len(frames) - 1]:
            a_hp, b_hp, line = frames[i]
            embed = Embed(title=f"{a.name} vs {b.name}", color=Color.orange(), description=line)
            embed.add_field(name=a.name, value=health_bar(a_hp, a.max_hp), inline=False)
            embed.add_field(name=b.name, value=health_bar(b_hp, b.max_hp), inline=False)
            if i == len(frames) - 1:
                owner = interaction.user if winner == 0 else opponent
                embed.color = Color.green()
                embed.description = f"{line}\n\n**{(a, b)[winner].name}** wins" + (
                    f", {owner.mention} takes **{2 * bet:,}** coins." if bet else ".")
            try:
                await message.edit(content=None, embed=embed, view=None)
            except HTTPException:
                return  # message deleted, the result is already paid out
            if i != len(frames) - 1:
                await asyncio.sleep(1)

    @staticmethod
    async def take(user_id: int, coins: int) -> bool:
        if coins == 0:
            return True
        user_data = await database.users.get_by_id(user_id)
        user_data.wallet -= coins
        return await database.users.update_by_id(user_data.id, user_data)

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
        await interaction.followup.send(embed=success_embed(f"{name} waves goodbye :wave:"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Pets(bot))
