from rich_pixels import Pixels
from rich.console import Console
import discord
from discord import app_commands, Interaction, Embed, Color
from discord.ext import commands
from pathlib import Path
import asyncio
import logging

import sys
import io
import traceback
import re

import wavelink

# local imports
from env import DISCORD_TOKEN, ENCRYPTION_KEY, INDEX_KEY, WAVELINK_PASSWORD, WAVELINK_URI
from redis.exceptions import RedisError

from utils.embeds import error_embed, success_embed
from utils.permissions import PermissionError
from utils.society.google import clear_caches as clear_google_caches
from database import database

from views.pagination import PaginationView, PageGenerator, Page

from config import config

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.voice_states = True # music

# command_prefix unused
# status is set by cogs/server/status.py (rotates through statuses in config.yml)
# max_messages: how many recent messages /logs can still show after they're edited or deleted
bot = commands.Bot(command_prefix="!", intents=intents, max_messages=10_000,
                   allowed_mentions=discord.AllowedMentions(everyone=False))

logs_buffer = io.StringIO()
MAX_LOG_SIZE = 2000

ANSI_ESCAPE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')

class DiscordLogger:
    """
    Replaces stdout with a buffer
    to pipe out to stdout and own log buffer.
    """
    def __init__(self, buffer, terminal, max_size):
        self.buffer = buffer
        self.terminal = terminal
        self.max_size = max_size
    
    def isatty(self):
        # prevents rich pixels from stripping colour escape codes
        # basically forwards isatty from original terminal pipe
        return getattr(self.terminal, 'isatty', lambda: False)()

    def write(self, message):
        self.terminal.write(message)

        # clears out colour escape characters for embed
        clean_message = ANSI_ESCAPE.sub('', message)
        current_content = self.buffer.getvalue() + clean_message

        # limits to 2k         
        if len(current_content) > self.max_size:
            current_content = current_content[-self.max_size:]
            
        self.buffer.seek(0)
        self.buffer.truncate(0)
        self.buffer.write(current_content)

    def flush(self):
        self.terminal.flush()
        self.buffer.flush()

sys.stdout = DiscordLogger(logs_buffer, sys.__stdout__, MAX_LOG_SIZE)
sys.stderr = DiscordLogger(logs_buffer, sys.__stderr__, MAX_LOG_SIZE)

async def is_owner(interaction: Interaction) -> bool:
    if not await bot.is_owner(interaction.user):
        raise app_commands.CheckFailure("Only the bot owner can use this.")
    return True


@bot.tree.command(name="view_logs", description="(Bot owner only) Show recent logs.")
@app_commands.describe(ephemeral="Only show the reply to you.")
@app_commands.check(is_owner)
async def view_logs(interaction: discord.Interaction, ephemeral: bool=True):
    log_content = logs_buffer.getvalue()

    empty_buffer = not log_content or log_content.strip() == ""

    embed = Embed(title="Logs", description=f"(Last {MAX_LOG_SIZE} characters) **<STDOUT>**:\n```\n{'EMPTY BUFFER' if empty_buffer else log_content}\n```", color=Color.onyx_theme())
    embed.set_thumbnail(url=config.log_img_url)
    embed.set_author(name=interaction.user.name, icon_url=interaction.user.display_avatar.url)

    await interaction.response.send_message(
        embed=embed,
        ephemeral=ephemeral
    )

@bot.tree.command(name="view_servers", description="(Bot owner only) View all servers bot is currently in.")
@app_commands.describe(ephemeral="Only show the reply to you.")
@app_commands.check(is_owner)
async def view_servers(interaction: discord.Interaction, ephemeral: bool=True):
    await interaction.response.defer(ephemeral=ephemeral)
    
    async def page_generator() -> PageGenerator:
        for guild in interaction.client.guilds:
            yield Page(
                name=f"{guild.name}",
                value=f"Member Count: {len(guild.members)}"
            )

    view = await PaginationView.create(interaction,
                                page_generator(),
                                title="View Servers",
                                description="Servers the bot is currently in.",
                                ephemeral=ephemeral)
    await view.wait()


@bot.tree.command(name="flush_cache", description="(Bot owner only) Clear saved answers from outside services.")
@app_commands.describe(memberships="Also clear the saved Rubric member lists, the fallback when Rubric is down (Default: False)")
async def flush_cache(interaction: discord.Interaction, memberships: bool = False):
    await interaction.response.defer(ephemeral=True)

    if not await bot.is_owner(interaction.user):
        await interaction.followup.send(embed=error_embed(">:( ur not owner"))
        return

    google = clear_google_caches()
    try:
        api = await database.cache.clear()
        members = await database.membership_cache.clear() if memberships else 0
    except RedisError as e:
        logging.warning(f"Couldn't flush the redis cache: {e}")
        await interaction.followup.send(embed=error_embed(
            f"Cleared {google} saved Google lookups, but Redis couldn't be reached so nothing else was cleared."))
        return

    logging.info(f"{interaction.user.id} flushed the cache")
    await interaction.followup.send(embed=success_embed(
        f"Cleared {api} saved API answers and {google} saved Google lookups"
        + (f", and {members} saved Rubric member lists." if memberships else ".")))


console = Console()

@bot.event
async def on_ready():
    logging.info("Bot ready :)")

async def load_cogs(skip: set[str]):
    # cogs are grouped by help category, e.g. cogs/games/poker.py
    for path in sorted(Path("cogs").glob("*/*.py")):
        if path.stem not in skip:
            await bot.load_extension(".".join(path.with_suffix("").parts))

async def setup_hook():
    if WAVELINK_URI:
        nodes = [wavelink.Node(uri=WAVELINK_URI, password=WAVELINK_PASSWORD)]
        # not awaited: it retries until lavalink is up, which would keep the whole bot offline
        bot.wavelink_connect = asyncio.create_task(wavelink.Pool.connect(nodes=nodes, client=bot, cache_capacity=100))  # type: ignore[attr-defined]
    else:
        logging.warning("WAVELINK_URI not set, music is disabled")
    await load_cogs(set() if WAVELINK_URI else {"music"})
    # once here, not in on_ready: that runs on every reconnect and init_db wipes pending otps
    logging.info("Initialising db...")
    await database.init_db()
    logging.info("Db initialised!")
    # create bot account for economy
    assert bot.user is not None
    await database.users.get_by_id(bot.user.id)
    await bot.tree.sync()

bot.setup_hook = setup_hook

@bot.tree.error
async def on_app_command_error(
    interaction: Interaction, error: app_commands.AppCommandError
):
    message : str
    if isinstance(error, app_commands.CommandNotFound):
        message = "Command not found."
    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"Wait {error.retry_after:.0f} seconds before using this again."
    elif isinstance(error, app_commands.TransformerError):
        # transformer exceptions get wrapped, show the original message
        message = f"Bad argument: {error.__cause__ or error}"
    elif isinstance(error, PermissionError):
        message = f"Permission error: {error}"
    elif isinstance(error, app_commands.CheckFailure):
        if interaction.response.is_done():
            return  # a cog's own error handler already replied
        message = str(error) or "You can't use this command here."
    else:
        # details can include internal ids, they're in the logs instead
        message = "Something went wrong, the owner can check `/view_logs`."
        traceback.print_exception(error) # used for printing logs via discord cmd

    embed = error_embed(message)
    # after a multi-step modal the command's own interaction was only answered with the modal
    interaction = interaction.extras.get("submit_interaction", interaction)
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)

async def main():
    assert DISCORD_TOKEN, "DISCORD_TOKEN must be set"
    # without these, bank, verification and contact details would be saved unencrypted
    assert ENCRYPTION_KEY and INDEX_KEY, "ENCRYPTION_KEY and INDEX_KEY must be set"
    
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("nah id win")
        
        # fuk u to the next guy reading the logs
        win = Pixels.from_image_path("win.jpg", resize=(100,100))
        console.print(win, crop=True)
