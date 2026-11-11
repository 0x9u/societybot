import asyncio
import re
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from utils.categories import ORDER

COGS_DIR = Path(__file__).parent.parent / "cogs"


async def load_bot() -> commands.Bot:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    for path in sorted(COGS_DIR.glob("*/*.py")):
        await bot.load_extension(f"cogs.{path.parent.name}.{path.stem}")
    return bot


def test_every_cog_is_in_a_category_folder():
    assert not list(COGS_DIR.glob("*.py")), "cogs go in cogs/<category>/"


def test_commands_fit_discord_limits():
    # discord rejects the whole sync if any of these are broken
    problems = []
    for command in command_tree.get_commands(type=discord.AppCommandType.chat_input):
        data = command.to_dict(command_tree)
        subs = data.get("options", [])
        if len(subs) > 25:
            problems.append(f"/{command.name}: {len(subs)} options")
        for sub in [data, *subs]:
            if not 1 <= len(sub.get("description", "")) <= 100:
                problems.append(f"/{command.name} {sub.get('name')}: description length")
            for option in sub.get("options", []):
                if option.get("type", 1) > 2 and not 1 <= len(option.get("description", "")) <= 100:
                    problems.append(f"/{command.name} {sub['name']} {option['name']}: option description length")
            if len(sub.get("options", [])) > 25:
                problems.append(f"/{command.name} {sub['name']}: too many options")
    assert not problems, problems


def test_every_command_has_a_help_category():
    missing = [c.name for c in command_tree.get_commands(type=discord.AppCommandType.chat_input) if c.extras.get("category") not in ORDER]
    assert not missing, missing


def test_tutorial_only_names_real_commands():
    from cogs.server.help import TUTORIAL
    names = {c.qualified_name for c in command_tree.walk_commands()}
    used = {m for _, text in TUTORIAL for m in re.findall(r"`/([a-z_ ]+?)(?: category:)?`", text)}
    assert used and used <= names, used - names
    assert all(len(text) <= 1024 for _, text in TUTORIAL)  # each section is an embed field


command_tree: app_commands.CommandTree = asyncio.run(load_bot()).tree

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
