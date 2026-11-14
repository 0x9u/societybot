import discord
from discord.ext import commands

from utils.games.balatro import Card

class CardRenderer:
    """Renders balatro cards using discord bot emojis"""

    def __init__(self):
        self._emojis: dict[str, discord.Emoji] = {}

    async def load(self, bot: commands.Bot) -> None:
        emojis = await bot.fetch_application_emojis()
        self._emojis = {e.name: e for e in emojis}

    def emoji_name(self, card: Card) -> str:
        return f"{card.rank.value}_of_{card.suit.value.lower()}"

    def render_card(self, card: Card) -> str:
        name = self.emoji_name(card)
        emoji = self._emojis.get(name)
        if not emoji:
            # str(card) already shows the enhancement and edition
            return f"`{card}`"

        suffix = ""
        if card.enhancement:
            suffix += f"({card.enhancement.value[0]})"
        if card.edition:
            suffix += f"[{card.edition.value[0]}]"
        return str(emoji) + suffix
    
    def render_hand(self, hand: list[Card]) -> str:
        return " ".join(self.render_card(card) for card in hand)
