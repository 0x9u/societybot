from discord.ext import commands, tasks
from discord import Activity, ActivityType, BaseActivity, CustomActivity, Streaming

from itertools import cycle

import logging

from config import config, StatusConfig

def to_activity(status: StatusConfig) -> BaseActivity:
    if status.type == "streaming":
        assert status.url is not None
        return Streaming(name=status.name, url=status.url)
    if status.type == "custom":
        return CustomActivity(name=status.name)
    return Activity(type=ActivityType[status.type], name=status.name)

class Status(commands.Cog):
    """ Rotates the bot's discord status, statuses and interval are set in config.yml """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.statuses = cycle(config.statuses)

    async def cog_load(self):
        if not config.statuses:
            logging.info("No statuses in config, status rotation disabled")
            return
        self.rotate_status.start()

    async def cog_unload(self):
        self.rotate_status.cancel()

    @tasks.loop(minutes=config.status_rotation_minutes)
    async def rotate_status(self):
        await self.bot.change_presence(activity=to_activity(next(self.statuses)))

    @rotate_status.before_loop
    async def before_rotate_status(self):
        await self.bot.wait_until_ready()

async def setup(bot: commands.Bot):
    await bot.add_cog(Status(bot))
