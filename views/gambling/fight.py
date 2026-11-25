import asyncio
from collections.abc import Awaitable, Callable
from functools import partial

from discord import ButtonStyle, Interaction
from discord.ui import Button, Modal, TextInput, View

from utils.economy.economy import MIN_BET
from utils.economy.house import take_bet
from utils.embeds import error_embed, success_embed


class FightBetForm(Modal):
    def __init__(self, lobby: "FightLobbyView", side: int):
        super().__init__(title=f"Bet on {lobby.names[side]}"[:45])
        self.lobby, self.side = lobby, side
        self.amount: TextInput = TextInput(label="Coins", placeholder=f"at least {MIN_BET:,}", max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction: Interaction):
        await self.lobby.bet(interaction, self.side, self.amount.value)


class FightLobbyView(View):
    def __init__(self, names: tuple[str, str], house_id: int, on_change: Callable[[], Awaitable[None]]):
        super().__init__(timeout=None)
        self.names, self.house_id, self.on_change = names, house_id, on_change
        self.bets: dict[int, tuple[int, int]] = {}  # user: (side, stake)
        self.open = True
        self.lock = asyncio.Lock()  # a bet is checked and taken in one go, so closing cant land in between
        self.buttons: list[Button] = []
        for side, style in ((0, ButtonStyle.danger), (1, ButtonStyle.primary)):
            button: Button = Button(label=f"Bet on {names[side]}"[:80], style=style)
            button.callback = partial(self.ask, side)
            self.add_item(button)
            self.buttons.append(button)

    def rename(self, names: tuple[str, str]) -> None:
        self.names = names
        for button, name in zip(self.buttons, names):
            button.label = f"Bet on {name}"[:80]

    def pools(self) -> tuple[int, int]:
        return (sum(s for side, s in self.bets.values() if side == 0),
                sum(s for side, s in self.bets.values() if side == 1))

    def switching(self, user_id: int, side: int) -> str | None:
        backed = self.bets.get(user_id)
        return None if backed is None or backed[0] == side else f"you already backed {self.names[backed[0]]}"

    async def ask(self, side: int, interaction: Interaction):
        problem = "bets are closed" if not self.open else self.switching(interaction.user.id, side)
        if problem:
            await interaction.response.send_message(embed=error_embed(problem), ephemeral=True)
            return
        await interaction.response.send_modal(FightBetForm(self, side))

    async def bet(self, interaction: Interaction, side: int, raw: str):
        await interaction.response.defer(ephemeral=True)
        try:
            amount = int(raw.replace(",", "").strip())
        except ValueError:
            await interaction.followup.send(embed=error_embed("that's not a number of coins"), ephemeral=True)
            return
        if amount < MIN_BET:
            await interaction.followup.send(embed=error_embed(f"bets start at {MIN_BET:,} coins"), ephemeral=True)
            return
        async with self.lock:
            problem = "bets closed while you were typing" if not self.open else self.switching(interaction.user.id, side)
            if problem is None and not await take_bet(interaction.user.id, self.house_id, amount):
                problem = "not enough coins to bet that"
            if problem is None:
                _, stake = self.bets.get(interaction.user.id, (side, 0))
                self.bets[interaction.user.id] = (side, stake + amount)
        if problem:
            await interaction.followup.send(embed=error_embed(problem), ephemeral=True)
            return
        await interaction.followup.send(
            embed=success_embed(f"bet {amount:,} on {self.names[side]}"), ephemeral=True)
        await self.on_change()

    async def close(self):
        async with self.lock:
            self.open = False
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True
