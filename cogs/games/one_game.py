from discord import GroupChannel
from discord.ext import commands
from utils.categories import GAMES
from discord import app_commands, Interaction, Embed, Color, PartialMessage, ButtonStyle, SelectOption, HTTPException
from discord.ui import View, Button, Select, button
from discord.utils import MISSING

import asyncio
import time

from utils.permissions import can_end_game
from utils.embeds import error_embed, redraw_game, success_embed
from config import config
from utils.games.one_game import OneGame, Card, Player, COLOURS, COLOUR_NAMES, MIN_PLAYERS, MAX_PLAYERS

TURN_SECONDS = config.games.one_turn_seconds
MAX_OPTIONS = 25


class Table:
    def __init__(self, channel_id: int, host_id: int):
        self.channel_id = channel_id
        self.host_id = host_id
        self.game = OneGame()
        self.message: PartialMessage | None = None
        self.view: "OneGameView"
        self.deadline: int | None = None
        self.timer: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.idle = 0  # timeouts in a row, a full lap of them = abandoned


def card_key(card: Card, colour: str | None = None) -> str:
    return f"{card.colour or '-'}|{card.value}|{colour or '-'}"

def parse_key(key: str) -> tuple[Card, str | None]:
    colour, value, chosen = key.split("|")
    return Card(None if colour == "-" else colour, value), None if chosen == "-" else chosen


def render(table: Table) -> Embed:
    game = table.game
    embed = Embed(title=":flower_playing_cards: One", color=Color.from_str({"R": "#e74c3c", "Y": "#f1c40f", "G": "#2ecc71",
                                                                "B": "#3498db"}[game.colour]) if game.started else Color.blurple())
    if not game.started:
        embed.description = (f"Host <@{table.host_id}> · {len(game.players)}/{MAX_PLAYERS} players\n"
                             f"Match the colour or number, first to empty their hand wins.\n"
                             f"Press **Join**, the host presses **Start** once {MIN_PLAYERS}+ are in.")
    else:
        embed.description = (f"Top card: **{game.top}** · colour {COLOURS[game.colour]} {COLOUR_NAMES[game.colour]}\n"
                             f"Direction: {':arrow_right:' if game.direction == 1 else ':arrow_left:'}")
        if game.winner:
            embed.description += f"\n\n:trophy: **{game.winner.name}** wins!"
        elif table.deadline:
            embed.description += f"\nTurn ends <t:{table.deadline}:R>"
    lines = []
    for p in game.players:
        playing = game.started and not game.winner and p is game.current
        tag = " :mega:" if p.id in game.called and len(p.hand) == 1 else ""
        lines.append(f"{'▶ ' if playing else ''}**{p.name}**" + (f": {len(p.hand)} cards{tag}" if game.started else ""))
    embed.add_field(name="Players", value="\n".join(lines) or "Nobody yet", inline=False)
    if game.log:
        embed.add_field(name="Play", value="\n".join(game.log[-5:])[:1024], inline=False)
    embed.set_footer(text="Press 🎴 My hand to see and play your cards, only you can see them")
    return embed


def hand_embed(game: OneGame, player: Player) -> Embed:
    hand = sorted(player.hand, key=lambda c: (c.colour or "Z", c.value))
    turn = "**It's your turn!**" if player is game.current and not game.winner else f"Waiting for {game.current.name}"
    return Embed(title=f"Your hand ({len(hand)})", color=Color.blurple(),
                 description=f"Top card: **{game.top}**\n{turn}\n\n" + "\n".join(map(str, hand)))


class PlaySelect(Select):
    def __init__(self, cog: "OneGameCog", table: Table, player: Player):
        options: list[SelectOption] = []
        for card in table.game.playable_cards(player):
            if card.colour is None:
                options += [SelectOption(label=f"{card} → {COLOUR_NAMES[c]}", value=card_key(card, c), emoji=e)
                            for c, e in COLOURS.items()]
            else:
                options.append(SelectOption(label=str(card), value=card_key(card)))
        super().__init__(placeholder="Play a card", options=options[:MAX_OPTIONS])
        self.cog, self.table = cog, table

    async def callback(self, interaction: Interaction):
        card, colour = parse_key(self.values[0])
        await self.cog.play(interaction, self.table, card, colour)


class OneGameView(View):
    def __init__(self, cog: "OneGameCog", table: Table):
        super().__init__(timeout=None)
        self.cog, self.table = cog, table
        self.refresh()

    def refresh(self):
        game = self.table.game
        playing = game.started and not game.winner
        self.join.disabled = self.start.disabled = game.started
        for item in (self.my_hand, self.draw, self.pass_, self.last_card, self.catch):
            item.disabled = not playing
        self.leave.disabled = bool(game.winner)

    @button(label="My hand", emoji="🎴", style=ButtonStyle.blurple)
    async def my_hand(self, interaction: Interaction, _: Button):
        await self.cog.show_hand(interaction, self.table)

    @button(label="Draw", style=ButtonStyle.grey)
    async def draw(self, interaction: Interaction, _: Button):
        await self.cog.move(interaction, self.table, lambda g, uid: g.draw(uid))

    @button(label="Pass", style=ButtonStyle.grey)
    async def pass_(self, interaction: Interaction, _: Button):
        await self.cog.move(interaction, self.table, lambda g, uid: g.pass_turn(uid))

    @button(label="Last card!", emoji="📣", style=ButtonStyle.green)
    async def last_card(self, interaction: Interaction, _: Button):
        await self.cog.move(interaction, self.table, lambda g, uid: g.call_last_card(uid))

    @button(label="Catch", emoji="🚨", style=ButtonStyle.red)
    async def catch(self, interaction: Interaction, _: Button):
        await self.cog.move(interaction, self.table, lambda g, uid: g.catch(uid))

    @button(label="Join", style=ButtonStyle.green, row=1)
    async def join(self, interaction: Interaction, _: Button):
        await self.cog.join(interaction, self.table)

    @button(label="Leave", style=ButtonStyle.red, row=1)
    async def leave(self, interaction: Interaction, _: Button):
        await self.cog.leave(interaction, self.table)

    @button(label="Start", style=ButtonStyle.blurple, row=1)
    async def start(self, interaction: Interaction, _: Button):
        await self.cog.start_game(interaction, self.table)


class OneGameCog(commands.GroupCog, name="one", description="One, a colour matching card game", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.tables: dict[int, Table] = {}

    @app_commands.command(name="start", description="Open a One game in this channel.")
    @app_commands.checks.bot_has_permissions(view_channel=True)  # board is edited w/ the bot's own access
    @app_commands.guild_only()
    async def start_table(self, interaction: Interaction):
        assert interaction.channel_id is not None
        if interaction.channel_id in self.tables:
            await interaction.response.send_message(embed=error_embed("There's already a game in this channel"), ephemeral=True)
            return
        table = Table(interaction.channel_id, interaction.user.id)
        table.game.players.append(Player(interaction.user.id, interaction.user.display_name[:32]))
        table.view = OneGameView(self, table)
        self.tables[interaction.channel_id] = table
        await interaction.response.send_message(embed=render(table), view=table.view)
        response = await interaction.original_response()
        # NOTE: InteractionMessage edits w/ the interaction token, which dies after 15 mins
        assert not isinstance(response.channel, GroupChannel)  # bots cant be in group dms
        table.message = response.channel.get_partial_message(response.id)

    @app_commands.command(name="end", description="Stop this channel's One game.")
    @app_commands.guild_only()
    async def end_table(self, interaction: Interaction):
        table = self.tables.get(interaction.channel_id or 0)
        if table is None:
            await interaction.response.send_message(embed=error_embed("There's no game here"), ephemeral=True)
            return
        if not can_end_game(interaction, table.host_id):
            await interaction.response.send_message(embed=error_embed("Only the host can end the game"), ephemeral=True)
            return
        await interaction.response.defer()
        async with table.lock:
            table.game.log.append("The game was stopped")
            await self.finish(table)
        await interaction.followup.send(embed=success_embed("Game stopped."))

    async def redraw(self, table: Table):
        await redraw_game(table, render, "One game")

    async def join(self, interaction: Interaction, table: Table):
        async with table.lock:
            game = table.game
            if game.started:
                await interaction.response.send_message(embed=error_embed("The game already started"), ephemeral=True)
            elif game.player(interaction.user.id):
                await interaction.response.send_message(embed=error_embed("You're already in"), ephemeral=True)
            elif len(game.players) >= MAX_PLAYERS:
                await interaction.response.send_message(embed=error_embed("The game is full"), ephemeral=True)
            else:
                game.players.append(Player(interaction.user.id, interaction.user.display_name[:32]))
                await interaction.response.defer()
                await self.redraw(table)

    async def leave(self, interaction: Interaction, table: Table):
        async with table.lock:
            game = table.game
            if game.player(interaction.user.id) is None:
                await interaction.response.send_message(embed=error_embed("You aren't in this game"), ephemeral=True)
                return
            game.leave(interaction.user.id)
            await interaction.response.defer()
            if interaction.user.id == table.host_id and game.players:
                table.host_id = game.players[0].id
            if not game.players or game.winner:
                await self.finish(table)
            elif game.started:
                await self.after_move(table)
            else:
                await self.redraw(table)  # no turn timer in the lobby

    async def start_game(self, interaction: Interaction, table: Table):
        async with table.lock:
            if interaction.user.id != table.host_id:
                await interaction.response.send_message(embed=error_embed("Only the host can start"), ephemeral=True)
                return
            if table.game.started or len(table.game.players) < MIN_PLAYERS:
                await interaction.response.send_message(embed=error_embed(f"You need at least {MIN_PLAYERS} players"), ephemeral=True)
                return
            table.game.start()
            await interaction.response.defer()
            await self.after_move(table)

    async def show_hand(self, interaction: Interaction, table: Table):
        game = table.game
        player = game.player(interaction.user.id)
        if player is None:
            await interaction.response.send_message(embed=error_embed("You aren't in this game"), ephemeral=True)
            return
        await interaction.response.send_message(embed=hand_embed(game, player), view=self.hand_view(table, player),
                                                ephemeral=True)

    def hand_view(self, table: Table, player: Player) -> View:
        if not table.game.playable_cards(player):
            return MISSING  # NOTE: send_message calls .is_finished() on anything but MISSING, so None crashes
        view = View(timeout=TURN_SECONDS)
        view.add_item(PlaySelect(self, table, player))
        return view

    async def play(self, interaction: Interaction, table: Table, card: Card, colour: str | None):
        async with table.lock:
            game = table.game
            if (error := game.play(interaction.user.id, card, colour)) is not None:
                await interaction.response.send_message(embed=error_embed(error), ephemeral=True)
                return
            table.idle = 0
            player = game.player(interaction.user.id)
            await interaction.response.edit_message(embed=hand_embed(game, player), view=None)  # type: ignore[arg-type]
            if game.winner:
                await self.finish(table)
            else:
                await self.after_move(table)

    async def move(self, interaction: Interaction, table: Table, action):
        async with table.lock:
            game = table.game
            actions = game.actions
            if (error := action(game, interaction.user.id)) is not None:
                await interaction.response.send_message(embed=error_embed(error), ephemeral=True)
                return
            table.idle = 0
            player = game.player(interaction.user.id)
            # after drawing show the card and let them play it straight away
            if player is not None and game.drew and player is game.current:
                await interaction.response.send_message(embed=hand_embed(game, player),
                                                        view=self.hand_view(table, player), ephemeral=True)
            else:
                await interaction.response.defer()
            if game.actions != actions:
                await self.after_move(table)
            else:
                await self.redraw(table)  # "last card" and "catch" dont change the turn, keep its timer

    async def after_move(self, table: Table):
        # caller holds the lock
        if table.timer is not None and table.timer is not asyncio.current_task():
            table.timer.cancel()
        table.deadline = int(time.time()) + TURN_SECONDS
        table.timer = asyncio.create_task(self.turn_timeout(table, table.game.actions))
        await self.redraw(table)

    async def turn_timeout(self, table: Table, actions: int):
        await asyncio.sleep(TURN_SECONDS)
        async with table.lock:
            game = table.game
            if game.winner or game.actions != actions or self.tables.get(table.channel_id) is not table:
                return  # someone moved in time
            player = game.current
            if not game.drew:
                game.draw(player.id)
            if game.current is player:
                game.pass_turn(player.id)
            game.log[-1] += " (timed out)"
            table.idle += 1
            if table.idle >= len(game.players):
                game.log.append("Nobody's playing, game stopped")
                await self.finish(table)
                return
            await self.after_move(table)

    async def finish(self, table: Table):
        # caller holds the lock
        if table.timer is not None and table.timer is not asyncio.current_task():
            table.timer.cancel()
        table.deadline = None
        await self.redraw(table)
        for item in table.view.children:
            if isinstance(item, Button):
                item.disabled = True
        if table.message is not None:
            try:
                await table.message.edit(view=table.view)
            except HTTPException:
                pass
        table.view.stop()
        self.tables.pop(table.channel_id, None)


async def setup(bot: commands.Bot):
    await bot.add_cog(OneGameCog(bot))
