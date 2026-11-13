from discord import GroupChannel
from discord.ext import commands
from utils.categories import GAMES
from discord import app_commands, Interaction, Embed, Color, PartialMessage, ButtonStyle, TextStyle
from discord.ui import View, Button, Modal, TextInput, button

import asyncio
import logging
import time

from database import database
from utils.permissions import can_end_game
from utils.embeds import error_embed, redraw_game, success_embed
from config import config
from utils.games.poker import Poker, Seat, MAX_PLAYERS, show, hand_name
from utils.economy.house import credit, debit

TURN_SECONDS = config.games.poker_turn_seconds
NEXT_HAND_SECONDS = config.games.poker_next_hand_seconds


class Table:
    def __init__(self, channel_id: int, host_id: int, buy_in: int, small_blind: int):
        self.channel_id = channel_id
        self.host_id = host_id
        self.buy_in = buy_in
        self.game = Poker(small_blind)
        self.message: PartialMessage | None = None
        self.view: PokerView
        self.lock = asyncio.Lock()
        # stacks when hand started, refunded if the bot dies mid hand
        self.pre_hand: dict[int, int] = {}
        self.deadline: int | None = None
        self.timer: asyncio.Task | None = None
        self.closed = False
        self.idle = 0  # timeouts in a row, a full lap of them = abandoned

    def escrow(self) -> dict[int, int]:
        return {s.id: self.pre_hand.get(s.id, s.stack) if self.game.running else s.stack for s in self.game.seats}


def render(table: Table) -> Embed:
    game = table.game
    embed = Embed(title=":black_joker: Texas Hold'em", color=Color.dark_green() if not table.closed else Color.dark_grey(),
                  description=f"Blinds {game.small_blind}/{game.big_blind} · Buy-in {table.buy_in} · Host <@{table.host_id}>")
    if table.closed:
        embed.description = (embed.description or "") + "\n**Table closed**, everyone has been cashed out."
    if game.running or game.results:
        embed.add_field(name="Board", value=" ".join(show(c) for c in game.board) or "No cards yet")
        embed.add_field(name="Pot", value=str(game.pot) if game.running else "-")

    turn = game.turn()
    lines = []
    for i, seat in enumerate(game.seats):
        if seat.leaving and not seat.in_hand:
            continue
        status = ("left" if seat.leaving else "folded" if seat.folded else "all in" if seat.all_in else "in")\
            if seat.in_hand else ("out of chips" if seat.stack == 0 else "waiting for next hand" if game.running else "")
        lines.append(f"{'▶ ' if seat is turn else ''}**{seat.name}**{' :radio_button:' if i == game.dealer and seat.in_hand else ''}"
                     f": {seat.stack} chips" + (f" · bet {seat.bet}" if seat.bet else "") + (f" · *{status}*" if status else ""))
    embed.add_field(name=f"Players ({len(lines)}/{MAX_PLAYERS})", value="\n".join(lines) or "Nobody yet", inline=False)

    if turn is not None:
        to_call = game.to_call(turn)
        embed.add_field(name="Turn", inline=False, value=f"<@{turn.id}> to act"
                        + (f", {to_call} to call" if to_call else "") + (f" · <t:{table.deadline}:R>" if table.deadline else ""))
    elif game.results:
        results = [f":trophy: **{r.seat.name}** wins {r.won}" + (f" with {r.hand}" if r.hand != "everyone else folded" else "")
                   for r in game.results]
        results += [f"{s.name} shows {' '.join(show(c) for c in s.hole)} ({hand_name(s.hole + game.board)})"
                    for s in game.revealed]
        embed.add_field(name="Result", value="\n".join(results)[:1024], inline=False)
    elif not table.closed:
        embed.add_field(name="Waiting", inline=False,
                        value="Press **Join** to buy in. The host presses **Start** once 2+ players are in.")
    if game.log:
        embed.add_field(name="Action", value="\n".join(game.log[-4:])[:1024], inline=False)
    embed.set_footer(text="Press 🃏 My cards to see your hand, only you can see it")
    return embed


class RaiseForm(Modal, title="Raise"):
    def __init__(self, table: Table, cog: "PokerCog", seat: Seat):
        super().__init__(timeout=TURN_SECONDS)
        self.table, self.cog = table, cog
        game = table.game
        self.amount = TextInput(label=f"Raise to (min {game.min_raise_to()}, max {seat.bet + seat.stack})",
                                placeholder=str(game.min_raise_to()), style=TextStyle.short, max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction: Interaction):
        if not self.amount.value.strip().isdecimal():
            await interaction.response.send_message(embed=error_embed("Enter a whole number"), ephemeral=True)
            return
        await self.cog.act(interaction, self.table, "raise", int(self.amount.value))


class PokerView(View):
    def __init__(self, table: Table, cog: "PokerCog"):
        super().__init__(timeout=None)
        self.table, self.cog = table, cog
        self.refresh()

    def refresh(self):
        game = self.table.game
        turn = game.turn()
        to_call = game.to_call(turn) if turn else 0
        self.check_call.label = f"Call {to_call}" if to_call else "Check"
        for item in (self.fold, self.check_call, self.raise_, self.all_in):
            item.disabled = turn is None or self.table.closed
        self.start.disabled = game.running or self.table.closed
        self.join.disabled = self.leave.disabled = self.my_cards.disabled = self.table.closed

    @button(label="Fold", style=ButtonStyle.red, row=0)
    async def fold(self, interaction: Interaction, _: Button):
        await self.cog.act(interaction, self.table, "fold")

    @button(label="Check", style=ButtonStyle.green, row=0)
    async def check_call(self, interaction: Interaction, _: Button):
        game = self.table.game
        seat = game.turn()
        await self.cog.act(interaction, self.table, "call" if seat and game.to_call(seat) else "check")

    @button(label="Raise", style=ButtonStyle.blurple, row=0)
    async def raise_(self, interaction: Interaction, _: Button):
        seat = self.table.game.turn()
        if seat is None or seat.id != interaction.user.id:
            await interaction.response.send_message(embed=error_embed("It's not your turn"), ephemeral=True)
            return
        await interaction.response.send_modal(RaiseForm(self.table, self.cog, seat))

    @button(label="All in", style=ButtonStyle.grey, row=0)
    async def all_in(self, interaction: Interaction, _: Button):
        await self.cog.act(interaction, self.table, "all_in")

    @button(label="My cards", emoji="🃏", style=ButtonStyle.grey, row=1)
    async def my_cards(self, interaction: Interaction, _: Button):
        game = self.table.game
        seat = game.seat(interaction.user.id)
        if seat is None or not seat.hole or not seat.in_hand:
            await interaction.response.send_message(embed=error_embed("You aren't in this hand"), ephemeral=True)
            return
        best = hand_name(seat.hole + game.board)
        await interaction.response.send_message(ephemeral=True, embed=Embed(
            title="Your hand", color=Color.dark_green(),
            description=f"**{' '.join(show(c) for c in seat.hole)}**" + (f"\nBest hand: {best}" if best else "")
                        + ("\n*You folded*" if seat.folded else "")))

    @button(label="Join", style=ButtonStyle.green, row=1)
    async def join(self, interaction: Interaction, _: Button):
        await self.cog.join(interaction, self.table)

    @button(label="Leave", style=ButtonStyle.red, row=1)
    async def leave(self, interaction: Interaction, _: Button):
        await self.cog.leave(interaction, self.table)

    @button(label="Start", style=ButtonStyle.blurple, row=1)
    async def start(self, interaction: Interaction, _: Button):
        await self.cog.start_hand(interaction, self.table)


class PokerCog(commands.GroupCog, name="poker", description="Multiplayer Texas Hold'em", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.tables: dict[int, Table] = {}

    async def cog_load(self):
        # NOTE: tables dont survive a restart so refund whats left from last run. runs before gateway
        # connects so cant catch a table from this run, only needs the client not init_db
        for doc in await database.poker.take_all():
            for user_id, chips in doc.get("stacks", {}).items():
                await credit(int(user_id), chips)
            logging.info(f"Refunded poker table {doc['_id']}")

    @app_commands.command(name="start", description="Open a poker table in this channel.")
    @app_commands.describe(buy_in="Coins each player brings to the table",
                           small_blind="Small blind (Default: 1% of the buy-in)")
    @app_commands.checks.bot_has_permissions(view_channel=True)  # board is edited w/ the bot's own access
    @app_commands.guild_only()
    async def start_table(self, interaction: Interaction, buy_in: app_commands.Range[int, 100, 10_000_000],
                          small_blind: app_commands.Range[int, 1] | None = None):
        assert interaction.channel_id is not None
        if (existing := self.tables.get(interaction.channel_id)) and not existing.closed:
            await interaction.response.send_message(embed=error_embed("There's already a table in this channel"), ephemeral=True)
            return
        small_blind = small_blind or max(1, buy_in // 100)
        if small_blind * 2 > buy_in:
            await interaction.response.send_message(embed=error_embed("The big blind can't be more than the buy-in"), ephemeral=True)
            return
        table = Table(interaction.channel_id, interaction.user.id, buy_in, small_blind)
        table.view = PokerView(table, self)
        # claimed before the await so a second /poker start cant overwrite this table and its escrow
        self.tables[interaction.channel_id] = table
        try:
            paid = await debit(interaction.user.id, buy_in)
        except Exception:
            self.tables.pop(interaction.channel_id, None)
            raise
        if not paid:
            self.tables.pop(interaction.channel_id, None)
            await interaction.response.send_message(embed=error_embed(f"You need {buy_in} coins to buy in"), ephemeral=True)
            return
        if table.closed:  # /poker end happened during the buy in
            await credit(interaction.user.id, buy_in)
            await interaction.response.send_message(embed=error_embed("The table was closed, your coins are back"), ephemeral=True)
            return
        table.game.seats.append(Seat(interaction.user.id, interaction.user.display_name[:20], buy_in))
        await database.poker.save(table.channel_id, table.escrow())
        await interaction.response.send_message(embed=render(table), view=table.view)
        response = await interaction.original_response()
        # NOTE: InteractionMessage edits w/ the interaction token, which dies after 15 mins
        assert not isinstance(response.channel, GroupChannel)  # bots cant be in group dms
        table.message = response.channel.get_partial_message(response.id)

    @app_commands.command(name="end", description="Close this channel's poker table and cash everyone out.")
    @app_commands.guild_only()
    async def end_table(self, interaction: Interaction):
        table = self.tables.get(interaction.channel_id or 0)
        if table is None or table.closed:
            await interaction.response.send_message(embed=error_embed("There's no table here"), ephemeral=True)
            return
        if not can_end_game(interaction, table.host_id):
            await interaction.response.send_message(embed=error_embed("Only the host can end the table"), ephemeral=True)
            return
        await interaction.response.defer()
        async with table.lock:
            # hand in progress gets called off, everyone gets their chips from before it
            await self.close(table, table.escrow())
        await interaction.followup.send(embed=success_embed("Table closed, everyone has been cashed out."))

    async def redraw(self, table: Table):
        await redraw_game(table, render, "poker table")

    async def join(self, interaction: Interaction, table: Table):
        async with table.lock:
            game = table.game
            if table.closed:  # click can wait on the lock while the table closes
                await interaction.response.send_message(embed=error_embed("This table has closed"), ephemeral=True)
                return
            if game.seat(interaction.user.id) and not game.seat(interaction.user.id).leaving:  # type: ignore[union-attr]
                await interaction.response.send_message(embed=error_embed("You're already at the table"), ephemeral=True)
                return
            if len([s for s in game.seats if not s.leaving]) >= MAX_PLAYERS:
                await interaction.response.send_message(embed=error_embed("The table is full"), ephemeral=True)
                return
            if game.seat(interaction.user.id):
                await interaction.response.send_message(embed=error_embed("Wait for this hand to finish before rejoining"), ephemeral=True)
                return
            if not await debit(interaction.user.id, table.buy_in):
                await interaction.response.send_message(embed=error_embed(f"You need {table.buy_in} coins to buy in"), ephemeral=True)
                return
            game.seats.append(Seat(interaction.user.id, interaction.user.display_name[:20], table.buy_in))
            await database.poker.save(table.channel_id, table.escrow())
            await interaction.response.send_message(embed=success_embed(
                "You're in!" + (" You'll be dealt in next hand." if game.running else "")), ephemeral=True)
            await self.redraw(table)

    async def leave(self, interaction: Interaction, table: Table):
        async with table.lock:
            game = table.game
            seat = game.seat(interaction.user.id)
            if seat is None or seat.leaving:
                await interaction.response.send_message(embed=error_embed("You aren't at the table"), ephemeral=True)
                return
            if game.running:
                # NOTE: chips paid out once hand ends, removing the seat now would shift
                # the list indices the turn and dealer use
                game.leave(seat.id)
                message = ("You've folded and will be cashed out when this hand ends." if seat.in_hand
                           else "You'll be cashed out when this hand ends.")
            else:
                game.remove(seat)
                message = f"You cashed out {seat.stack} coins."
            if seat.id == table.host_id and (others := [s for s in game.seats if not s.leaving]):
                table.host_id = others[0].id
            # escrow first so a crash in between cant refund the chips again on restart
            await database.poker.save(table.channel_id, table.escrow())
            if not game.running:
                await credit(seat.id, seat.stack)
            await interaction.response.send_message(embed=success_embed(message), ephemeral=True)
            if not game.seats:
                await self.close(table, {})  # otherwise the empty lobby blocks /poker start here
                return
            if game.running and not seat.in_hand:
                await self.redraw(table)  # after_action would reset the acting player's timer
            else:
                await self.after_action(table)

    async def start_hand(self, interaction: Interaction, table: Table):
        async with table.lock:
            if interaction.user.id != table.host_id:
                await interaction.response.send_message(embed=error_embed("Only the host can start"), ephemeral=True)
                return
            if table.game.running or not table.game.can_start():
                await interaction.response.send_message(embed=error_embed("You need at least 2 players with chips"), ephemeral=True)
                return
            await interaction.response.defer()
            await self.deal(table)

    async def deal(self, table: Table):
        # caller holds the lock
        table.pre_hand = {s.id: s.stack for s in table.game.seats}
        table.game.start_hand()
        await database.poker.save(table.channel_id, table.escrow())
        await self.after_action(table)

    async def act(self, interaction: Interaction, table: Table, action: str, raise_to: int = 0):
        async with table.lock:
            if (error := table.game.act(interaction.user.id, action, raise_to)) is not None:
                await interaction.response.send_message(embed=error_embed(error), ephemeral=True)
                return
            table.idle = 0
            await interaction.response.defer()
            await self.after_action(table)

    async def after_action(self, table: Table):
        # caller holds the lock
        # timeout task calls this too, it mustnt cancel itself
        if table.timer is not None and table.timer is not asyncio.current_task():
            table.timer.cancel()
        table.timer, table.deadline = None, None
        game = table.game
        if game.running:
            table.deadline = int(time.time()) + TURN_SECONDS
            table.timer = asyncio.create_task(self.turn_timeout(table, game.actions))
        elif table.pre_hand:
            # hand just finished
            table.pre_hand = {}
            await database.poker.save(table.channel_id, table.escrow())
            asyncio.create_task(self.next_hand(table))
        await self.redraw(table)

    async def turn_timeout(self, table: Table, actions: int):
        await asyncio.sleep(TURN_SECONDS)
        async with table.lock:
            game = table.game
            seat = game.turn()
            if seat is None or game.actions != actions:
                return  # someone acted in time
            game.act(seat.id, "check" if "check" in game.legal(seat) else "fold")
            game.log[-1] += " (timed out)"
            table.idle += 1
            if table.idle >= len(game.seats):
                await self.close(table, table.escrow())
                return
            await self.after_action(table)

    async def next_hand(self, table: Table):
        await asyncio.sleep(NEXT_HAND_SECONDS)
        async with table.lock:
            if table.closed or table.game.running:
                return
            game = table.game
            gone = [s for s in game.seats if s.leaving or s.stack == 0]
            for seat in gone:
                game.remove(seat)
            # escrow first so a crash in between cant refund the chips again on restart
            await database.poker.save(table.channel_id, table.escrow())
            for seat in gone:
                await credit(seat.id, seat.stack)
            if game.seats and table.host_id not in [s.id for s in game.seats]:
                table.host_id = game.seats[0].id
            if not game.can_start():
                await self.close(table, table.escrow())
                return
            await self.deal(table)

    async def close(self, table: Table, stacks: dict[int, int]):
        # caller holds the lock
        # NOTE: the idle timeout calls this from the timer itself, cancelling it would skip the refunds
        if table.timer is not None and table.timer is not asyncio.current_task():
            table.timer.cancel()
        table.closed = True
        table.game.street = None
        table.game.seats = []
        # escrow first so a crash in between cant refund the chips again on restart
        await database.poker.delete(table.channel_id)
        for user_id, chips in stacks.items():
            await credit(user_id, chips)
        self.tables.pop(table.channel_id, None)
        await self.redraw(table)
        table.view.stop()


async def setup(bot: commands.Bot):
    await bot.add_cog(PokerCog(bot))
