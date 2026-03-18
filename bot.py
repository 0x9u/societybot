import discord
from discord import app_commands, Interaction
from discord.ext import commands
import os
import logging

# local imports
from env import DISCORD_TOKEN
from utils.embeds import error_embed
from database import database

# here cause it just looks so fucking cool

from rich_pixels import Pixels
from rich.console import Console

console = Console()
icon = Pixels.from_image_path("icon.webp", resize=(40,40))
console.print(icon, crop=True)

intents = discord.Intents.default()
intents.message_content = True

activity = discord.Activity(
    type=discord.ActivityType.streaming, name=":3"
)

# command_prefix unused
bot = commands.Bot(command_prefix="!", activity=activity, intents=intents)

@bot.event
async def on_ready():
    logging.info("Bot ready :3")

    logging.info("Initialising db...")
    await database.init_db()
    logging.info("Db initialised!")
    
    # create bot account for economy
    await database.users.get_by_id(bot.user.id)
    try:
        await bot.tree.sync()
    except Exception as e:
        logging.error(f"Error syncing commands: {e}")
        await bot.close()

async def load_cogs():
    for filename in os.listdir("./cogs"):
        if filename.endswith(".py"):
            await bot.load_extension(f"cogs.{filename[:-3]}")

@bot.tree.error
async def on_app_command_error(
    interaction: Interaction, error: app_commands.AppCommandError
):
    message : str
    if isinstance(error, app_commands.CommandNotFound):
        message = "Command not found."
        await interaction.followup.send(
            embed=error_embed()
        )
    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"Command is on cooldown. (wait for {error.retry_after:.2f} seconds)"
    elif isinstance(error, commands.BadArgument):
        message = f"Bad argument: {error}"
    else:
        message = f"Unknown error: {error}"

    embed = error_embed(message)
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed)
    else:
        await interaction.response.send_message(embed=embed)

async def main():
    assert DISCORD_TOKEN, "DISCORD_TOKEN must be set"
    
    async with bot:
        await load_cogs()
        await bot.start(DISCORD_TOKEN)

if __name__ == "__main__":
    import asyncio
    
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("nah id win")
        
        # fuk u to the next guy reading the logs
        win = Pixels.from_image_path("win.jpg", resize=(100,100))
        console.print(win, crop=True)
