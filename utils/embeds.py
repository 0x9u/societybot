from discord import Embed, Color, Forbidden, HTTPException
from discord.abc import Messageable


def error_embed(content: str) -> Embed:
    return Embed(title="Error", description=content, color=Color.red())

def success_embed(content: str) -> Embed:
    return Embed(title="Success", description=content, color=Color.green())

def inquiry_embed(content: str) -> Embed:
    return Embed(title="Inquiry", description=content, color=Color.blue())

"""
For tasks that you failed, **NOT** for errors.
"""
def fail_embed(content: str) -> Embed:
    return Embed(title="Fail", description=content, color=Color.red())

async def dm_quietly(user: Messageable, embed: Embed) -> None:
    try:
        await user.send(embed=embed)
    except (Forbidden, HTTPException):
        pass  # dms closed
