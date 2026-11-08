from discord import User, Member, Embed, Message, ButtonStyle, Interaction, Color, WebhookMessage, Forbidden
from discord.ui import View, Button, button
from utils.embeds import error_embed, success_embed

import random
import asyncio

from enum import Enum
from typing import Self, cast

class Ended(Enum):
    user1 = 1
    user2 = 2
    tie = 3

class Spot(Enum):
    empty = 0
    user1 = 1
    user2 = 2

RED_EMOJI = ":red_circle:"
YELLOW_EMOJI = ":yellow_circle:"
BLACK_EMOJI = ":black_circle:"

NUMBER_EMOJIS = [f'{i}\ufe0f\u20e3' for i in range(1, 8)]

ROWS = 6
COLS = 7

class Connect4View(View):
    @classmethod
    async def create(cls, user: User | Member, opponent: User | Member, interaction: Interaction) -> Self:        
        user1, user2 = random.sample([user, opponent], 2)
        
        message = cast(WebhookMessage, await interaction.followup.send(embed=Embed(title="Loading...", color=Color.blue())))
        
        view = cls(user1, user2, message)        
        
        # wait 1 sec to prevent edit before send
        await asyncio.sleep(1)
        
        await message.edit(embed=view.embed, view=view)
        await view.wait()

        return view
    
    def __init__(self, user1: User | Member, user2: User | Member, message: Message):
        super().__init__(timeout=120)
        self.user1 = user1
        self.user2 = user2
        self.embed = Embed(
            title="Connect 4",
            description=f"Turn: {self.user1.mention}",
        )
        self.message = message

        # turn
        self.user1_turn : bool = True

        self.state : list[list[Spot]] = [[Spot.empty for _ in range(COLS)] for _ in range(ROWS)]

        self.embed.add_field(name="", value="".join(NUMBER_EMOJIS), inline=False)
        for _ in range(ROWS):
            self.embed.add_field(name="", value="".join([BLACK_EMOJI for _ in range(COLS)]), inline=False)

        for col in range(COLS):
            self.add_item(self._create_column_button(col))
    
    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True

        self.embed.description = "Game timed out!"
        
        await self.message.edit(embed=self.embed, view=self)
    
    def check_column_free(self, col: int) -> int:
        # get lowest col free
        for row in range(ROWS - 1, -1, -1):
            if self.state[row][col] == Spot.empty: 
                return row
        return -1
    
    async def show(self, interaction: Interaction):
        try:
            await self.message.edit(embed=self.embed, view=self)
        except Forbidden:  # the bot can't see this channel, only an interaction token can edit there
            self.message = await interaction.edit_original_response(embed=self.embed, view=self)

    async def render_game(self, interaction: Interaction, status: str | None = None):
        # get each col of each row and render one by one
        # in embed
        
        self.embed.set_field_at(0, name="", value="".join(NUMBER_EMOJIS), inline=False)
        for row in range(ROWS):
            row_col = ""
            for col in range(COLS):
                if self.state[row][col] == Spot.empty:
                    row_col += BLACK_EMOJI
                elif self.state[row][col] == Spot.user1:
                    row_col += RED_EMOJI
                else:
                    row_col += YELLOW_EMOJI
            self.embed.set_field_at(row + 1, name="", value=row_col, inline=False)
        
        self.embed.description = status or f"Turn: {self.user1.mention if self.user1_turn else self.user2.mention}"

        await self.show(interaction)
    
    def check_win(self) -> Ended | None:
        directions = [
            (0, 1), (1, 1), (1, 0), (1, -1)
        ]
        
        tie = True
        
        for row in range(ROWS):
            for col in range(COLS):
                if self.state[row][col] != Spot.empty:
                    for direction in directions:
                        if self.check_direction(row, col, direction):
                            return Ended(self.state[row][col].value)
                else:
                    tie = False

        return Ended.tie if tie else None
    
    def check_direction(self, row : int, col : int, direction: tuple[int, int]) -> bool:
        for i in range(4):
            new_row = row + direction[0] * i
            new_col = col + direction[1] * i

            # no need to check new_row < 0
            if new_row >= ROWS or new_col < 0 or new_col >= COLS \
                or self.state[new_row][new_col] != self.state[row][col]:
                return False
        
        return True

    def _create_column_button(self, col : int):
        button = Button(label=NUMBER_EMOJIS[col], style=ButtonStyle.primary)

        async def callback(interaction: Interaction):
            # checks before any await, so a double click can't place two pieces in one turn
            if (
                self.user1_turn
                and interaction.user.id != self.user1.id
                or not self.user1_turn
                and interaction.user.id != self.user2.id
            ):
                await interaction.response.send_message(embed=error_embed("It's not your turn!"), ephemeral=True)
                return

            row = self.check_column_free(col)
            if row == -1:
                await interaction.response.send_message(embed=error_embed("Column is full!"), ephemeral=True)
                return

            self.state[row][col] = Spot.user1 if self.user1_turn else Spot.user2
            # edits with the bot token, the followup's webhook token stops working after 15 minutes
            self.message = interaction.message or self.message
            winner = self.check_win()
            if winner is None:
                self.user1_turn = not self.user1_turn
                await interaction.response.defer()
                await self.render_game(interaction)
                return

            self.stop()  # before any await, so a double click can't play on
            await interaction.response.defer()

            if winner == Ended.tie:
                result = "It's a tie!"
            else:
                result = f"{(self.user1 if winner == Ended.user1 else self.user2).mention} won!"

            for child in self.children:
                if isinstance(child, Button):
                    child.disabled = True

            await self.render_game(interaction, result)
            await interaction.followup.send(embed=success_embed(result))

        button.callback = callback
        return button
    
    @button(label="Quit", style=ButtonStyle.danger)
    async def quit_button(self, interaction: Interaction, _button: Button):
        await interaction.response.defer()
        if interaction.user.id not in [self.user1.id, self.user2.id]:
            await interaction.followup.send(embed=error_embed("You are not in the game!"), ephemeral=True)
            return
        result = f"Game ended by {interaction.user.mention}."
        await interaction.followup.send(embed=success_embed(result))
        for child in self.children:
            if isinstance(child, Button):
                child.disabled = True
        self.message = interaction.message or self.message
        self.embed.description = result
        await self.show(interaction)
        self.stop()
