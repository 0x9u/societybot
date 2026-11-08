from discord import Embed, Interaction, User, Member, ButtonStyle, Color
from discord.ui import View, Button, button

from database import database

from utils.embeds import error_embed
from utils.games.blackjack import Round, hand_value
from config import config

MIN_BET = config.gambling.min_bet

class BlackJackView(View):
    @classmethod
    async def create(cls, bot_id: int, interaction: Interaction, bet: int):
        if bet < MIN_BET:
            await interaction.followup.send(embed=error_embed(f"You must bet at least {MIN_BET} or more coins"))
            return None

        user_data = await database.users.get_by_id(interaction.user.id)
        bot_data = await database.users.get_by_id(bot_id)
        # a blackjack pays 3:2
        if bot_data.wallet < int(bet * 2.5):
            await interaction.followup.send(embed=error_embed("The house doesn't have enough coins to make that bet."))
            return None

        user_data.wallet -= bet
        bot_data.wallet += bet
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.followup.send(embed=error_embed("You don't have enough coins to bet"))
            return None
        await database.users.update_by_id(bot_data.id, bot_data)

        view = cls(bot_id, interaction.user, Round(bet))
        view.refresh_buttons()
        message = await interaction.followup.send(embed=view.render(), view=view, wait=True)
        if not view.round.over:
            await view.wait()

        returned = view.round.finish()
        if returned:
            bot_data = await database.users.get_by_id(bot_id)
            user_data = await database.users.get_by_id(interaction.user.id)
            bot_data.wallet -= returned
            user_data.wallet += returned
            # the house still pays out if concurrent games drained it
            await database.users.update_by_id(bot_data.id, bot_data, guard=False)
            await database.users.update_by_id(user_data.id, user_data)

        await message.edit(embed=view.render(returned), view=None)

    def __init__(self, bot_id: int, user: User | Member, round_: Round):
        super().__init__(timeout=120)
        self.bot_id = bot_id
        self.user = user
        self.round = round_
        self.busy = False  # a bet is being taken, ignore clicks until it's done

    def staked(self) -> int:
        return self.round.bet if self.round.surrendered else sum(h.bet for h in self.round.hands)

    def render(self, returned: int | None = None) -> Embed:
        final = returned is not None
        embed = Embed(title="Blackjack", description=f"pls dont gamble too much :pray: (bet: {self.staked()})",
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
        if self.busy or self.round.over:  # a click now could change a round that is settling
            await interaction.response.defer()
            return False
        return True

    async def update(self, interaction: Interaction):
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.render(), view=self)
        # only now: stopping wakes create(), and its result must not land before this older picture
        if self.round.over:
            self.stop()

    async def take_extra_bet(self, interaction: Interaction, amount: int) -> bool:
        user_data = await database.users.get_by_id(self.user.id)
        bot_data = await database.users.get_by_id(self.bot_id)
        user_data.wallet -= amount
        if not await database.users.update_by_id(user_data.id, user_data):
            await interaction.response.send_message(embed=error_embed(f"You need {amount} more coins for that"), ephemeral=True)
            return False
        bot_data.wallet += amount
        await database.users.update_by_id(bot_data.id, bot_data)
        return True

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
        if not self.round.can_double:
            await interaction.response.defer()
            return
        self.busy = True
        try:
            if not await self.take_extra_bet(interaction, self.round.hand.bet):
                return
            self.round.double()
        finally:
            self.busy = False
        await self.update(interaction)

    @button(label="Split", style=ButtonStyle.blurple)
    async def split_button(self, interaction: Interaction, _: Button):
        if not self.round.can_split:
            await interaction.response.defer()
            return
        self.busy = True
        try:
            if not await self.take_extra_bet(interaction, self.round.hand.bet):
                return
            self.round.split()
        finally:
            self.busy = False
        await self.update(interaction)

    @button(label="Surrender", style=ButtonStyle.grey)
    async def surrender_button(self, interaction: Interaction, _: Button):
        if not self.round.can_surrender:
            await interaction.response.defer()
            return
        self.round.surrendered = True
        await self.update(interaction)
