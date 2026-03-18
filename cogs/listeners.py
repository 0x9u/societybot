from discord import Message, Member, NotFound
from discord.ext import commands
from utils.detect import get_keyword_count
from database import database, CooldownType
from config import config

import logging


class Listener(commands.Cog):
    """
    Contains listeners that are required
    to persist through its whole lifetime
    (e.g. on_message)
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot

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

        user_data = await database.users.get_by_id(message.author.id)
        user_data.word_count += count

        logging.debug(f"Word count: {user_data.word_count}")

        mapping = self.currency_cooldown.get(
            user_data.cooldown_type, self.currency_cooldown[CooldownType.medium])
        bucket = mapping.get_bucket(message)
        retry_after = bucket.update_rate_limit()

        # check if cooldown is over
        if retry_after is None:
            coins = config.base_currency_reward * count
            user_data.add_xp(config.message_xp_reward * count)
            user_data.wallet += coins

            #await message.channel.send(f"Received {config.base_currency_reward * count} coins"
            #                           f" and {config.message_xp_reward * count} xp!")

        await database.users.update_by_id(user_data.id, user_data)
    
    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        guild_id = member.guild.id
        user_id = member.id

        server_config = await database.verify.get_by_id(guild_id)
        
        if server_config is None:
            return
        
        verified = await database.verify.get_verified_user_by_id(guild_id, user_id)
        if verified is None:
            return
        
        try:
            role = await member.guild.fetch_role(server_config.verify_role_id)
        except NotFound:
            logging.warning("Couldn't give role to already verified member.")
            return

        await member.add_roles(role)



async def setup(bot):
    await bot.add_cog(Listener(bot))
