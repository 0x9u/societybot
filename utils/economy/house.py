from discord import Interaction

from database import database
from utils.embeds import error_embed
from utils.economy.economy import MIN_BET


async def debit(user_id: int, coins: int) -> bool:
    # False (nothing taken) if the user can't afford it
    if coins <= 0:
        return True
    user_data = await database.users.get_by_id(user_id)
    user_data.wallet -= coins
    return await database.users.update_by_id(user_data.id, user_data)


async def take_bet(user_id: int, house_id: int, coins: int) -> bool:
    # False (nothing moved) if the user can't afford it
    if not await debit(user_id, coins):
        return False
    bot_data = await database.users.get_by_id(house_id)
    bot_data.wallet += coins
    await database.users.update_by_id(bot_data.id, bot_data)
    return True


async def place_bet(interaction: Interaction, house_id: int, bet: int, max_multiplier: float) -> bool:
    # bet goes to the house first, so the house can always pay out what it promised
    bot_data = await database.users.get_by_id(house_id)
    # the bet itself goes to the house, so it only has to find the rest of the top payout
    max_bet = int(bot_data.wallet // (max_multiplier - 1))
    if bet > max_bet:
        await interaction.followup.send(embed=error_embed(
            f"The house can only cover bets up to {max_bet:,} right now." if max_bet >= MIN_BET
            else "The house is out of coins right now."))
        return False
    if not await take_bet(interaction.user.id, house_id, bet):
        await interaction.followup.send(embed=error_embed("You don't have enough coins to bet"))
        return False
    return True


async def credit(user_id: int, coins: int):
    if coins <= 0:
        return
    user_data = await database.users.get_by_id(user_id)
    user_data.wallet += coins
    await database.users.update_by_id(user_data.id, user_data)


async def pay_out(house_id: int, user_id: int, coins: int):
    if coins <= 0:
        return
    bot_data = await database.users.get_by_id(house_id)
    bot_data.wallet -= coins
    # the house still pays out if concurrent games drained it
    await database.users.update_by_id(bot_data.id, bot_data, guard=False)
    await credit(user_id, coins)


async def restore_cooldown(user_id: int, key: str, previous_ready: int):
    # undo a claim_cooldown when the command failed for reasons that aren't the user's fault
    user_data = await database.users.get_by_id(user_id)
    user_data.cooldowns[key] = previous_ready
    await database.users.update_by_id(user_data.id, user_data)
