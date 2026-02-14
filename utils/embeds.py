from discord import Embed, Color


def error_embed(content: str) -> Embed:
    return Embed(title="Error", description=content, color=Color.red())

def success_embed(content: str) -> Embed:
    return Embed(title="Success", description=content, color=Color.green())

"""
For tasks that you failed, **NOT** for errors.
"""
def fail_embed(content: str) -> Embed:
    return Embed(title="Fail", description=content, color=Color.red())
