import asyncio

from discord import Embed, Interaction, User, Member, ButtonStyle, Color
from discord.ui import View, Button, button

from utils.embeds import error_embed
from utils.economy.house import place_bet, pay_out, take_bet
from utils.games.blackjack import Round, hand_value

class BlackJackView(View):
    @classmethod
    async def create(cls, bot_id: int, interaction: Interaction, bet: int):
        # a blackjack pays 3:2
        if not await place_bet(interaction, bot_id, bet, 2.5):
            return None

        view = cls(bot_id, interaction.user, Round(bet))
        view.refresh_buttons()
        message = await interaction.followup.send(embed=view.render(), view=view, wait=True)
        if not view.round.over:
            await view.wait()

        async with view.lock:  # a double or split still taking its bet lands before the round settles
            returned = view.round.finish()
        await pay_out(bot_id, interaction.user.id, returned)

        await message.edit(embed=view.render(returned), view=None)

    def __init__(self, bot_id: int, user: User | Member, round_: Round):
        super().__init__(timeout=120)
        self.bot_id = bot_id
        self.user = user
        self.round = round_
        self.lock = asyncio.Lock()  # held while a bet is taken so clicks and the timeout wait for it

    def staked(self) -> int:
        return self.round.bet if self.round.surrendered else sum(h.bet for h in self.round.hands)

    def render(self, returned: int | None = None) -> Embed:
        final = returned is not None
        embed = Embed(title="Blackjack", description=f"Bet: {self.staked()}",
                      color=Color.blurple())
        dealer = self.round.dealer
        embed.add_field(name="Dealer", inline=False,
                        value=f"{' '.join(dealer)} ({hand_value(dealer)})" if final else f"{dealer[0]} 🂠")
        for i, hand in enumerate(self.round.hands):
            playing = not final and not self.round.over and i == self.round.active
            status = " bust" if hand.bust else " doubled" if hand.doubled else ""
            embed.add_field(name=f"{'▶ ' if playing else ''}Hand {i + 1} (bet {hand.bet})", inline=False,
                            value=f"{' '.join(hand.cards)} ({hand.value}){status}")
        if final:
            net = returned - self.staked()
            embed.color = Color.green() if net > 0 else Color.light_grey() if net == 0 else Color.red()
            outcome = ("You surrendered and got half back" if self.round.surrendered
                       else f"You won **{net}** coins!" if net > 0
                       else "Push, you got your bet back" if net == 0
                       else f"You lost **{-net}** coins")
            embed.add_field(name="Result", value=outcome, inline=False)
        return embed

    def refresh_buttons(self):
        enabled = {"Hit": True, "Stand": True, "Double Down": self.round.can_double,
                   "Split": self.round.can_split, "Surrender": self.round.can_surrender}
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = self.round.over or not enabled.get(item.label or "", False)

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the user who started this game can play!", ephemeral=True)
            return False
        if self.lock.locked() or self.round.over:  # a click now could change a round thats settling
            await interaction.response.defer()
            return False
        return True

    async def update(self, interaction: Interaction):
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.render(), view=self)
        # NOTE: only now, stopping wakes create() and its result must not land before this older picture
        if self.round.over:
            self.stop()

    async def take_extra_bet(self, interaction: Interaction) -> bool:
        if await take_bet(self.user.id, self.bot_id, self.round.hand.bet):
            return True
        await interaction.response.send_message(embed=error_embed(f"You need {self.round.hand.bet} more coins for that"),
                                                ephemeral=True)
        return False

    @button(label="Hit", style=ButtonStyle.green)
    async def hit_button(self, interaction: Interaction, _: Button):
        self.round.hit()
        await self.update(interaction)

    @button(label="Stand", style=ButtonStyle.red)
    async def stand_button(self, interaction: Interaction, _: Button):
        self.round.stand()
        await self.update(interaction)

    @button(label="Double Down", style=ButtonStyle.blurple)
    async def double_down_button(self, interaction: Interaction, _: Button):
        async with self.lock:
            if not self.round.can_double:
                await interaction.response.defer()
                return
            if not await self.take_extra_bet(interaction):
                return
            self.round.double()
        await self.update(interaction)

    @button(label="Split", style=ButtonStyle.blurple)
    async def split_button(self, interaction: Interaction, _: Button):
        async with self.lock:
            if not self.round.can_split:
                await interaction.response.defer()
                return
            if not await self.take_extra_bet(interaction):
                return
            self.round.split()
        await self.update(interaction)

    @button(label="Surrender", style=ButtonStyle.grey)
    async def surrender_button(self, interaction: Interaction, _: Button):
        if not self.round.can_surrender:
            await interaction.response.defer()
            return
        self.round.surrendered = True
        await self.update(interaction)
