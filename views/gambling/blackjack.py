from discord import Embed, Message, Interaction, User, ButtonStyle
from discord.ui import View, Button
import discord.ui
import asyncio
import random

from database import database

from utils.embeds import error_embed

from enum import Enum

class Ended(Enum):
    player = "player"
    dealer = "dealer"
    tie = "tie"
    surrender = "surrender"
    none = "none"

# stolen and modified from my old code 2

class BlackJackView(View):
    message : Message
    user: User
    embed : Embed
    card_display_user : list[str]
    card_display_dealer : list[str]
    ended: Ended = Ended.none
    double_down : bool = False
    
    @classmethod
    async def create(cls, bot_id : int, interaction : Interaction, bet : int, **kwargs):
        user_data = await database.users.get_by_id(interaction.user.id)
        
        if user_data.wallet < bet:
            await interaction.followup.send(embed=error_embed("You don't have enough coins to bet"))
            return None

        if bet < 10:
            await interaction.followup.send(embed=error_embed("You must bet at least 10 or more coins"))
            return None
        
        bot_data = await database.users.get_by_id(bot_id)
        
        if bot_data.wallet < bet:
            await interaction.followup.send(
                embed=error_embed("The house doesn't have enough coins to make that bet."))
            return None
        
        user_data.wallet -= bet
        bot_data.wallet += bet
        
        await database.users.update_by_id(user_data.id, user_data)
        await database.users.update_by_id(bot_data.id, bot_data)
        
        embed = Embed(**kwargs, title="Blackjack", description=
                      f"pls dont gamble too much :pray: (coins: {bet})")
        
        embed.add_field(name="Your Deck", value="Cards: ", inline=False)
        embed.add_field(name="Dealer Deck", value="Cards: ", inline=False)
        
        message : Message = await interaction.followup.send(embed=embed)
        
        view = cls(message, interaction.user, embed)
        
        await message.edit(embed=embed, view=view)
        
        await view.deal_initial_cards()
        
        await view.wait()
        
        user_data = await database.users.get_by_id(interaction.user.id)
        bot_data = await database.users.get_by_id(bot_id)
        
        match view.ended:
            case Ended.player:
                if view.double_down:
                    embed.add_field(
                        name="You won! (Double down)", value="You won 2x", inline=False
                    )
                    user_data.wallet += 2 * bet
                    bot_data.wallet -= 2 * bet
                else:
                    embed.add_field(
                        name="You won!", value="You won 1.5x", inline=False
                    )
                    user_data.wallet += int(bet * 1.5)
                    bot_data.wallet -= int(bet * 1.5)
            case Ended.dealer:
                embed.add_field(
                    name="You lost or timed out!", value="You lost all your coins.", inline=False
                )
            case Ended.tie:
                embed.add_field(
                    name="You tied!", value="You got your money back!", inline=False
                )
                user_data.wallet += bet
                bot_data.wallet += bet
            case Ended.surrender:
                embed.add_field(
                    name="You surrendered", value="You got half your money back", inline=False
                )
                user_data.wallet += bet // 2
                bot_data.wallet -= bet // 2
        
        await database.users.update_by_id(user_data.id, user_data)
        await database.users.update_by_id(bot_data.id, bot_data)
        
        await message.edit(embed=embed, view=None)

    
    def __init__(self, message : Message, user: User, embed : Embed):
        super().__init__(timeout=120)
        self.message = message
        self.user = user
        self.embed = embed
        self.card_display_user = []
        self.card_display_dealer = []
        
    async def deal_initial_cards(self):
        self.card_display_user.append(self.display_card(random.randint(1, 10)))
        self.card_display_user.append(self.display_card(random.randint(1, 10)))

        self.card_display_dealer.append(self.display_card(random.randint(1, 10)))
        self.card_display_dealer.append(self.display_card(random.randint(1, 10)))

        await self.update_embed()

        await self.message.edit(embed=self.embed, view=self)

        await self.check_win()

    def display_card(self, card: int) -> str:
        if card == 10:
            # display as J, Q, K
            return random.choice(["J", "Q", "K"])
        elif card == 1:
            return "A"
        else:
            return str(card)
      
    def count_total(self, cards: list[str]) -> int:
        total = 0
        ace_count = 0
        for card in cards:
            if card in ["J", "Q", "K"]:
                total += 10
            elif card == "A":
                total += 11
                ace_count += 1
            else:
                total += int(card)
        
        while total > 21 and ace_count > 0:
            total -= 10
            ace_count -= 1

        return total

    async def check_win(self) -> bool:
        if (self.count_total(self.card_display_user) >= 21 
                or self.count_total(self.card_display_dealer) >= 21):
            if (self.count_total(self.card_display_user) == 21 
                and self.count_total(self.card_display_dealer) == 21):
                self.ended = Ended.tie
            elif (self.count_total(self.card_display_user) == 21 
                  or self.count_total(self.card_display_dealer) > 21):
                self.ended = Ended.player
            elif (self.count_total(self.card_display_user) > 21 
                or self.count_total(self.card_display_dealer) == 21):
                self.ended = Ended.dealer
            
            self.stop()
            await self.message.edit(embed=self.embed)
            return True
        return False
    
    async def update_embed(self):
        self.embed.set_field_at(0, name="Your Deck", value=f"Cards: {', '.join(self.card_display_user)}", inline=False)
        self.embed.set_field_at(1, name="Dealer Deck", value=f"Cards: {', '.join(self.card_display_dealer)}", inline=False)
    
    async def dealer_turn(self):
        
        #if self.count_total(self.card_display_dealer) < 17:
        card = random.randint(1, 10)
        self.card_display_dealer.append(self.display_card(card))

        await self.update_embed()

        await self.message.edit(embed=self.embed, view=self)
        await self.check_win()

    @discord.ui.button(label="Hit", style=ButtonStyle.green)
    async def hit_button(self, interaction: Interaction, button: Button):   
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            await interaction.response.send_message("Only the user who started this game can hit!", ephemeral=True)
            return

        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.label == "Double Down":
                item.disabled = True

        card = random.randint(1, 10)
        self.card_display_user.append(self.display_card(card))
        
        await self.update_embed()
        
        await self.message.edit(embed=self.embed, view=self)

        if await self.check_win():
            return

        await self.dealer_turn()
    
    @discord.ui.button(label="Stand", style=ButtonStyle.red)
    async def stand_button(self, interaction: Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            await interaction.response.send_message("Only the user who started this game can stand!", ephemeral=True)
            return
        
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.label == "Double Down":
                item.disabled = True
        
        await self.dealer_turn()
        
    @discord.ui.button(label="Double Down", style=ButtonStyle.blurple)
    async def double_down_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            await interaction.response.send_message("Only the user who started this game can double down!", ephemeral=True)
            return

        self.double_down = True

        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        
        self.card_display_user.append(self.display_card(random.randint(1, 10)))
        
        await self.update_embed()
        
        await self.message.edit(embed=self.embed, view=self)

        if await self.check_win():
            return

        # disable surrender button
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.label == "Surrender":
                item.disabled = True
        
        while self.ended == Ended.none:
          await asyncio.sleep(1)
          await self.dealer_turn()
        
    @discord.ui.button(label="Surrender", style=discord.ButtonStyle.danger)
    async def surrender_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()

        if self.user.id != interaction.user.id:
            await interaction.response.send_message("Only the user who started this game can surrender!", ephemeral=True)
            return

        self.ended = Ended.surrender

        self.stop()
