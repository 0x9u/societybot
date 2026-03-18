from discord import Color, Embed, Interaction, User
from discord.ext import commands
from discord import app_commands

from typing import Optional

import aiohttp

from dataclasses import dataclass

from utils.embeds import error_embed

from database import database

from views import PaginationView, PageData, Page

GATCHA_ROLL_ENDPOINT = "https://wikigacha.com/api/gacha"
GATCHA_CARD_ENDPOINT = "https://wikigacha.com/api/card"

@dataclass
class GatchaCard:
    id: int
    title: str
    abstract: str
    image_url: Optional[str]
    true_attack: int
    true_defense: int
    quality_score : float
    rarity_rank : str

class GatchaWiki(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    gatcha_wiki_group = app_commands.Group(name="gatcha_wiki", description="Gatcha Wiki Commands")
    async def _request_gatcha_roll(self, amount: int) -> Optional[list[GatchaCard]]:
        async with aiohttp.ClientSession() as session:
            req_data = {
                "packState": {
                    "balance": 10, # doesnt change if I change balance
                    "lastRefillAt": 0
                },
                "guaranteedSrPlus": 0,
                "lang": "EN"
            }

            async with session.post(GATCHA_ROLL_ENDPOINT, json=req_data) as resp:
                if resp.status == 200:
                    data = await resp.json()

                    cards_data = data["cards"][:amount]
                    
                    cards : list[GatchaCard] = []

                    for card_data in cards_data:
                        cards.append(GatchaCard(
                            id=card_data["id"],
                            title=card_data["title"],
                            abstract=card_data["abstract"],
                            image_url=card_data["image_url"],
                            true_attack=card_data["true_attack"],
                            true_defense=card_data["true_defense"],
                            quality_score=card_data["quality_score"],
                            rarity_rank=card_data["rarity_rank"]
                        ))
                    return cards
                else:
                    return None
    
    async def _fetch_card(self, card_id: int) -> Optional[GatchaCard]:
        async with aiohttp.ClientSession() as session:
            payload = {
                "id" : card_id,
                "lang" : "EN"
            }
            async with session.get(GATCHA_CARD_ENDPOINT, params=payload) as resp:
                if resp.status == 200:
                    card_data = await resp.json()

                    return GatchaCard(
                        id=card_data["id"],
                        title=card_data["title"],
                        abstract=card_data["abstract"],
                        image_url=card_data["image_url"],
                        true_attack=card_data["true_attack"],
                        true_defense=card_data["true_defense"],
                        quality_score=card_data["quality_score"],
                        rarity_rank=card_data["rarity_rank"]
                    )
                
                else:
                    return None

    @staticmethod
    def card_embed(card: GatchaCard) -> Embed:
        embed = Embed(
                title=card.title,
                description=card.abstract,
                color=Color.onyx_theme()
            )

        embed.add_field(name="Rarity", value=card.rarity_rank, inline=True)
        embed.add_field(name="Stats", value=f"True Attack: {card.true_attack} | True Defense: {card.true_defense}", inline=True)
        embed.set_footer(text=f"Card ID: {card.id} | Quality: {card.quality_score}")
        
        if card.image_url:
            embed.set_image(url=card.image_url)

        return embed
    
    @gatcha_wiki_group.command(name="inspect", description="Inspect a card.")
    @app_commands.describe(card_id="Id of the card.")
    async def inspect(self, interaction: Interaction, card_id: int):
        await interaction.response.defer()

        card = await self._fetch_card(card_id)
        if card is not None:
            await interaction.followup.send(embed=GatchaWiki.card_embed(card))
        else:
            await interaction.followup.send(embed=error_embed(f"Card ID {card_id} doesn't exist."))


    @gatcha_wiki_group.command(name="roll", description="Roll for a random character.")
    @app_commands.describe(amount="Amount of cards to roll (MAX 10, will be capped between 1 to 10).")
    async def roll(self, interaction: Interaction, amount: int):
        await interaction.response.defer()

        amount = min(max(amount, 1), 10)

        cards = await self._request_gatcha_roll(amount)

        if not cards:
            await interaction.followup.send(embed=error_embed("Failed to retrieve cards from the wiki."))
            return

        for card in cards:
            await interaction.followup.send(embed=GatchaWiki.card_embed(card))
        
        await database.users.insert_gatcha_wiki_cards(interaction.user.id, list(map(lambda x: x.id , cards)))

    @gatcha_wiki_group.command(name="list", description="List all available characters in your wiki.")
    @app_commands.describe(user="User whose cards you want to view. (Not provided is yourself)")
    async def list_wiki(self, interaction: Interaction, user: User = None):
        await interaction.response.defer()

        user_id = interaction.user.id if user is None else user.id

        user_data = await database.users.get_by_id(user_id)
        
        if user_data is None or not user_data.gatcha_wiki:
            await interaction.followup.send(embed=error_embed("Your collection is empty! Use `/gatcha_wiki roll` first."))
            return

        page_data: list[Page] = []

        
        for card_id in user_data.gatcha_wiki:
            card = await self._fetch_card(card_id)
            if card:
                page_data.append(Page(
                    name=f"{card.title} ({card.rarity_rank})",
                    value=f"Card ID: `{card.id}` | Quality: {card.quality_score} | True Attack: {card.true_attack} True Defense: {card.true_defense}"
                ))

        if not page_data:
            await interaction.followup.send(embed=error_embed("Could not load card details from the wiki."))
            return

        display_user = interaction.user if user is None else user

        view = await PaginationView.create(
            interaction=interaction,
            data=page_data,
            title=f"{display_user.display_name}'s Gatcha Collection",
            color=Color.onyx_theme(),
            inline=False
        )
        await view.wait()

async def setup(bot: commands.Bot):
    await bot.add_cog(GatchaWiki(bot))