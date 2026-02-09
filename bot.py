import discord
from discord import app_commands, Interaction
from discord.ext import commands
import os
import logging

# local imports
from env import DISCORD_TOKEN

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
    if isinstance(error, app_commands.CommandNotFound):
        await interaction.response.send_message(
            "Command not found.", ephemeral=True
        )
    elif isinstance(error, app_commands.CommandOnCooldown):
        await interaction.response.send_message(
            "Command is on cooldown.", ephemeral=True
        )
    else:
        await interaction.response.send_message(
            f"An error occurred: {error}", ephemeral=True
        )
        logging.error(f"Unknown error occured: {error}")

async def main():
    assert DISCORD_TOKEN, "DISCORD_TOKEN must be set"
    
    async with bot:
        await load_cogs()
        await bot.start(DISCORD_TOKEN)

if __name__ == "__main__":
    import asyncio
    
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
