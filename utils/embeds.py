from discord import Embed, Color, HTTPException, Guild
from discord.abc import Messageable
import logging


SUCCESS_COLOR = Color(0x57F287)
ERROR_COLOR = Color(0xED4245)
FAIL_COLOR = Color(0xF0883E)
BRAND_COLOR = Color(0x5865F2)
MUTED_COLOR = Color(0x71717A)


def error_embed(content: str) -> Embed:
    return Embed(title="❌ Error", description=content, color=ERROR_COLOR)

def success_embed(content: str) -> Embed:
    return Embed(title="✅ Success", description=content, color=SUCCESS_COLOR)

def inquiry_embed(content: str) -> Embed:
    return Embed(title="💬 Inquiry", description=content, color=BRAND_COLOR)

"""
For tasks that you failed, **NOT** for errors.
"""
def fail_embed(content: str) -> Embed:
    return Embed(title="🚧 Fail", description=content, color=FAIL_COLOR)

def progress_bar(done: int, total: int, width: int = 10) -> str:
    filled = min(width, width * max(done, 0) // total) if total > 0 else 0
    return f"`{'█' * filled}{'░' * (width - filled)}` {done:,}/{total:,}"

def from_server(embed: Embed, guild: Guild | None) -> Embed:
    # a dm has no server of its own, and people share the bot across societies
    return embed.set_footer(text=f"From {guild.name}") if guild else embed


async def dm_quietly(user: Messageable, embed: Embed) -> None:
    try:
        await user.send(embed=embed)
    except HTTPException:
        pass  # dms closed


async def redraw_game(game, render, name: str) -> None:
    if game.message is None:
        return
    game.view.refresh()
    try:
        await game.message.edit(embed=render(game), view=game.view)
    except HTTPException:
        logging.warning(f"Couldn't update {name} in {game.channel_id}")
