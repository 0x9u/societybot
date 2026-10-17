from discord.ext import commands
from discord import app_commands, Interaction, User, Member, Embed, Color, Message
from database import database, CooldownType

from utils.embeds import error_embed, success_embed, fail_embed
from utils.detect import get_keyword_count
from config import config

import logging
import random
import time


class Currency(commands.GroupCog, name="currency", description="Currency commands"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

        self.last_rob_cooldown: dict[int, int] = {}
        self.currency_cooldown = {
            CooldownType.short: commands.CooldownMapping.from_cooldown(1, config.short_cooldown, commands.BucketType.user),
            CooldownType.medium: commands.CooldownMapping.from_cooldown(1, config.medium_cooldown, commands.BucketType.user),
            CooldownType.long: commands.CooldownMapping.from_cooldown(
                1, config.long_cooldown, commands.BucketType.user)
        }

    @commands.Cog.listener()
    async def on_message(self, message: Message):
        if message.author.bot:
            return

        count = get_keyword_count(message.content)
        
        # prevent too many users in db
        if count == 0:
            return

        user_data = await database.users.get_by_id(message.author.id)
        user_data.word_count += count

        logging.debug(f"Word count: {user_data.word_count}")

        mapping = self.currency_cooldown.get(
            user_data.cooldown_type, self.currency_cooldown[CooldownType.medium])
        bucket = mapping.get_bucket(message)
        retry_after = bucket.update_rate_limit() if bucket else None

        # check if cooldown is over
        if retry_after is None:
            coins = config.base_currency_reward * count
            user_data.add_xp(config.message_xp_reward * count)
            user_data.wallet += coins

        await database.users.update_by_id(user_data.id, user_data)

    @app_commands.command(name="balance", description="Display the wallet and bank balance of the user.")
    async def balance(self, interaction: Interaction, user: User | Member | None = None):
        await interaction.response.defer()

        if not user:
            user = interaction.user

        user_data = await database.users.get_by_id(user.id)

        embed = Embed(
            title="Balance",
            description=f"{user.name}, you have {user_data.wallet} coins in your wallet and {user_data.bank} coins in the bank.",
            color=Color.blue(),
        )
        embed.set_author(name=user.name, icon_url=user.display_avatar.url)

        await interaction.followup.send(embed=embed)

    @app_commands.command(name="deposit", description="Deposit coins from the wallet to the bank.")
    async def deposit(self, interaction: Interaction, amount: int):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        if amount < 1:
            await interaction.followup.send(
                embed=error_embed("You must deposit 1 or more coins"))
            return

        if user_data.wallet < amount:
            await interaction.followup.send(
                embed=error_embed("You don't have enough coins in your wallet to deposit"))
            return

        if user_data.bank + amount > user_data.bank_limit:
            await interaction.followup.send(embed=error_embed("Depositing this amount would exceed your bank limit "
                                                              f"({user_data.bank + amount} > {user_data.bank_limit})"))
            return

        user_data.wallet -= amount
        user_data.bank += amount

        await database.users.update_by_id(user_data.id, user_data)

        await interaction.followup.send(embed=success_embed(f"You deposited {amount} coins to the bank"))

    @app_commands.command(name="withdraw", description="Withdraw coins from the bank to the wallet.")
    async def withdraw(self, interaction: Interaction, amount: int):
        await interaction.response.defer()

        user_data = await database.users.get_by_id(interaction.user.id)

        if amount < 1:
            await interaction.followup.send(embed=error_embed("You must withdraw 1 or more coins"))
            return

        if user_data.bank < amount:
            await interaction.followup.send(
                embed=error_embed("You don't have enough coins in your bank to withdraw"
                                  f" (you only have {user_data.bank} coins)"))
            return

        user_data.bank -= amount
        user_data.wallet += amount

        await database.users.update_by_id(user_data.id, user_data)

        await interaction.followup.send(embed=success_embed(f"You withdrew {amount} coins from the bank"))

    @app_commands.command(name="transfer", description="Transfer coins from one user to another.")
    @app_commands.describe(user="The user to transfer coins to", amount="The amount of coins to transfer")
    async def transfer(self, interaction: Interaction, user: User, amount: int):
        await interaction.response.defer()

        if amount < 1:
            await interaction.followup.send(embed=error_embed("You must transfer 1 or more coins"))
            return

        if user.id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("You can't transfer coins to yourself"))
            return

        assert self.bot.user is not None
        if user.id == self.bot.user.id:
            await interaction.followup.send(embed=error_embed("Bruh why would you try transfer coins to the bot?"))
            return

        sender_data = await database.users.get_by_id(interaction.user.id)
        receiver_data = await database.users.get_by_id(user.id)

        if sender_data.wallet < amount:
            await interaction.followup.send(
                embed=error_embed("You don't have enough coins in your wallet to transfer"
                                  f" (you only have {sender_data.wallet} coins)"))
            return

        sender_data.wallet -= amount
        receiver_data.wallet += amount

        await database.users.update_by_id(sender_data.id, sender_data)
        await database.users.update_by_id(receiver_data.id, receiver_data)

        await interaction.followup.send(embed=success_embed(f"You transferred {amount} coins to {user.name}"))

    @app_commands.command(name="rob", description="Rob another user's wallet.")
    @app_commands.describe(user="The user to rob")
    async def rob(self, interaction: Interaction, user: User):
        await interaction.response.defer()

        if user.id == interaction.user.id:
            await interaction.followup.send(embed=error_embed("You can't rob yourself"))
            return

        assert self.bot.user is not None
        if user.id == self.bot.user.id:
            await interaction.followup.send(embed=error_embed("Bruh why would you try rob the bot?"))
            return

        victim_user_data = await database.users.get_by_id(user.id)
        user_data = await database.users.get_by_id(interaction.user.id)

        if victim_user_data.wallet < 1:
            await interaction.followup.send(embed=error_embed("You can't rob a brokie"))
            return

        last_robbed = self.last_rob_cooldown.get(interaction.user.id, 0)

        cooldowns = {
            CooldownType.short: config.short_cooldown,
            CooldownType.medium: config.medium_cooldown,
            CooldownType.long: config.long_cooldown
        }
        
        cooldown_time = cooldowns.get(user_data.cooldown_type, config.medium_cooldown)
        time_left = cooldown_time - (int(time.time()) - last_robbed)

        if time_left > 0:
            await interaction.followup.send(embed=error_embed(f"You can't rob again for {time_left} seconds"))
            return

        chance = random.randint(0, 100)

        # todo: implement chance multiplier system
        
        self.last_rob_cooldown[interaction.user.id] = int(time.time())

        if chance > 75:
            amount = random.randint(1, victim_user_data.wallet)

            robbed_dry = amount == victim_user_data.wallet
            victim_wallet = victim_user_data.wallet

            xp_earnt = int(config.base_rob_xp_reward * 2 *
                           (victim_wallet/max(victim_wallet * 2, amount)))
            user_data.add_xp(xp_earnt)

            victim_user_data.wallet -= amount
            user_data.wallet += amount

            await database.users.update_by_id(victim_user_data.id, victim_user_data)
            await database.users.update_by_id(user_data.id, user_data)

            if robbed_dry:
                await interaction.followup.send(embed=success_embed(f"You stole all of {user.name}'s coins ({amount}) :skull:"
                                                                    f" and earned {xp_earnt} xp"))
            else:
                await interaction.followup.send(embed=success_embed(f"You robbed {user.name} for {amount} coins"
                                                                    f" and earned {xp_earnt} xp"))
        else:
            await interaction.followup.send(
                embed=fail_embed(f"You failed to rob {user.name}, better luck next time lol"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Currency(bot))
