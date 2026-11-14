from discord import GroupChannel
from discord.ext import commands
from utils.categories import GAMES
from discord import app_commands, Interaction, Embed, Color, PartialMessage, ButtonStyle, SelectOption
from discord.ui import View, Button, Select, button

import asyncio
import time

from utils.permissions import can_end_game
from utils.embeds import error_embed, redraw_game, success_embed
from config import config
from utils.games.mafia import Mafia, Player, ROLE_INFO, MAFIA, DOCTOR, DETECTIVE, MIN_PLAYERS, MAX_PLAYERS, SKIP

NIGHT_SECONDS = config.games.mafia_night_seconds
DAY_SECONDS = config.games.mafia_day_seconds
ROLE_EMOJI = {MAFIA: ":knife:", DOCTOR: ":stethoscope:", DETECTIVE: ":mag_right:", "villager": ":farmer:"}


class Lobby:
    def __init__(self, channel_id: int, host_id: int):
        self.channel_id = channel_id
        self.host_id = host_id
        self.game = Mafia()
        self.message: PartialMessage | None = None
        self.view: "MafiaView"
        self.deadline: int | None = None
        # set once everyone acted so a phase can end early
        self.ready = asyncio.Event()
        self.lock = asyncio.Lock()
        self.idle = 0  # phases in a row nobody touched


def render(lobby: Lobby) -> Embed:
    game = lobby.game
    over = game.phase == "over"
    title = {"lobby": ":detective: Mafia: waiting for players", "night": f":crescent_moon: Mafia: night {game.day}",
             "day": f":sunny: Mafia: day {game.day}", "over": ":detective: Mafia: game over"}[game.phase]
    embed = Embed(title=title, color=Color.dark_purple() if game.phase == "night" else Color.gold())
    if game.phase == "lobby":
        embed.description = (f"Host <@{lobby.host_id}> · {len(game.players)}/{MAX_PLAYERS} players\n"
                             f"Press **Join**, the host presses **Start** once {MIN_PLAYERS}+ are in.")
    elif game.phase == "night":
        embed.description = "Everyone sleeps. Mafia, doctor and detective: press **Night action**."
    elif game.phase == "day":
        embed.description = "Discuss who's mafia, then press **Vote**. A lynch needs a clear lead over skip."
    else:
        embed.description = f"**{'The town' if game.winner == 'town' else 'The mafia'} wins!** :tada:" if game.winner else "The game was stopped."
    if lobby.deadline and not over:
        embed.description += f"\nPhase ends <t:{lobby.deadline}:R>"

    def line(p: Player) -> str:
        voted = " :white_check_mark:" if game.phase == "day" and p.id in game.votes else ""
        role = f" ({ROLE_EMOJI[p.role]} {p.role})" if over or not p.alive else ""
        return f"{'' if p.alive else ':skull: '}{p.name}{role}{voted}"

    alive = [line(p) for p in game.players if p.alive]
    dead = [line(p) for p in game.players if not p.alive]
    embed.add_field(name=f"Alive ({len(alive)})", value="\n".join(alive) or "Nobody", inline=True)
    if dead:
        embed.add_field(name=f"Dead ({len(dead)})", value="\n".join(dead), inline=True)
    if game.log:
        embed.add_field(name="What happened", value="\n".join(game.log[-5:])[:1024], inline=False)
    embed.set_footer(text="Roles and night actions are only shown to you")
    return embed


class TargetSelect(Select):
    def __init__(self, cog: "MafiaCog", lobby: Lobby, user_id: int, voting: bool):
        game = lobby.game
        options = [SelectOption(label=p.name[:100], value=str(p.id)) for p in game.targets(user_id)][:24]
        if voting:
            options.append(SelectOption(label="Skip (nobody)", value=str(SKIP), emoji="⏭️"))
        super().__init__(placeholder="Pick someone", options=options)
        self.cog, self.lobby, self.voting = cog, lobby, voting

    async def callback(self, interaction: Interaction):
        await self.cog.pick(interaction, self.lobby, int(self.values[0]), self.voting)


class MafiaView(View):
    def __init__(self, cog: "MafiaCog", lobby: Lobby):
        super().__init__(timeout=None)
        self.cog, self.lobby = cog, lobby
        self.refresh()

    def refresh(self):
        phase = self.lobby.game.phase
        self.join.disabled = self.start.disabled = phase != "lobby"
        self.night_action.disabled = phase != "night"
        self.vote.disabled = phase != "day"
        self.my_role.disabled = phase in ("lobby", "over")
        self.leave.disabled = phase == "over"

    @button(label="Join", style=ButtonStyle.green)
    async def join(self, interaction: Interaction, _: Button):
        await self.cog.join(interaction, self.lobby)

    @button(label="Leave", style=ButtonStyle.red)
    async def leave(self, interaction: Interaction, _: Button):
        await self.cog.leave(interaction, self.lobby)

    @button(label="Start", style=ButtonStyle.blurple)
    async def start(self, interaction: Interaction, _: Button):
        await self.cog.start_game(interaction, self.lobby)

    @button(label="My role", emoji="🎭", style=ButtonStyle.grey, row=1)
    async def my_role(self, interaction: Interaction, _: Button):
        game = self.lobby.game
        me = game.player(interaction.user.id)
        if me is None:
            await interaction.response.send_message(embed=error_embed("You aren't in this game"), ephemeral=True)
            return
        text = ROLE_INFO[me.role] + ("" if me.alive else "\n*You're dead, no talking about the game!*")
        if me.role == MAFIA:
            team = [p.name for p in game.alive(MAFIA) if p is not me]
            text += "\nYour team: " + (", ".join(team) or "just you")
        await interaction.response.send_message(embed=Embed(title="Your role", description=text, color=Color.dark_red()),
                                                ephemeral=True)

    @button(label="Night action", emoji="🌙", style=ButtonStyle.grey, row=1)
    async def night_action(self, interaction: Interaction, _: Button):
        await self.cog.show_targets(interaction, self.lobby, voting=False)

    @button(label="Vote", emoji="🗳️", style=ButtonStyle.grey, row=1)
    async def vote(self, interaction: Interaction, _: Button):
        await self.cog.show_targets(interaction, self.lobby, voting=True)


class MafiaCog(commands.GroupCog, name="mafia", description="Find the mafia before they find you", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.lobbies: dict[int, Lobby] = {}

    @app_commands.command(name="start", description="Open a mafia game in this channel.")
    @app_commands.checks.bot_has_permissions(view_channel=True)  # board is edited w/ the bot's own access
    @app_commands.guild_only()
    async def start_lobby(self, interaction: Interaction):
        assert interaction.channel_id is not None
        if interaction.channel_id in self.lobbies:
            await interaction.response.send_message(embed=error_embed("There's already a game in this channel"), ephemeral=True)
            return
        lobby = Lobby(interaction.channel_id, interaction.user.id)
        lobby.game.players.append(Player(interaction.user.id, interaction.user.display_name[:32]))
        lobby.view = MafiaView(self, lobby)
        self.lobbies[interaction.channel_id] = lobby
        await interaction.response.send_message(embed=render(lobby), view=lobby.view)
        response = await interaction.original_response()
        # NOTE: InteractionMessage edits w/ the interaction token, which dies after 15 mins
        assert not isinstance(response.channel, GroupChannel)  # bots cant be in group dms
        lobby.message = response.channel.get_partial_message(response.id)

    @app_commands.command(name="end", description="Stop this channel's mafia game.")
    @app_commands.guild_only()
    async def end_lobby(self, interaction: Interaction):
        lobby = self.lobbies.get(interaction.channel_id or 0)
        if lobby is None:
            await interaction.response.send_message(embed=error_embed("There's no game here"), ephemeral=True)
            return
        if not can_end_game(interaction, lobby.host_id):
            await interaction.response.send_message(embed=error_embed("Only the host can end the game"), ephemeral=True)
            return
        await interaction.response.defer()
        lobby.game.phase = "over"
        lobby.game.log.append("The game was stopped")
        lobby.ready.set()
        await self.finish(lobby)
        await interaction.followup.send(embed=success_embed("Game stopped."))

    async def redraw(self, lobby: Lobby):
        await redraw_game(lobby, render, "mafia game")

    async def join(self, interaction: Interaction, lobby: Lobby):
        async with lobby.lock:
            game = lobby.game
            if game.phase != "lobby":
                await interaction.response.send_message(embed=error_embed("The game already started"), ephemeral=True)
            elif game.player(interaction.user.id):
                await interaction.response.send_message(embed=error_embed("You're already in"), ephemeral=True)
            elif len(game.players) >= MAX_PLAYERS:
                await interaction.response.send_message(embed=error_embed("The game is full"), ephemeral=True)
            else:
                game.players.append(Player(interaction.user.id, interaction.user.display_name[:32]))
                await interaction.response.defer()
                await self.redraw(lobby)

    async def leave(self, interaction: Interaction, lobby: Lobby):
        async with lobby.lock:
            game = lobby.game
            if game.player(interaction.user.id) is None:
                await interaction.response.send_message(embed=error_embed("You aren't in this game"), ephemeral=True)
                return
            game.leave(interaction.user.id)
            if interaction.user.id == lobby.host_id and game.players:
                lobby.host_id = next((p.id for p in game.players if p.alive), game.players[0].id)
            await interaction.response.defer()
            if game.phase == "lobby" and not game.players:
                await self.finish(lobby)
                return
            self.check_ready(lobby)
            await self.redraw(lobby)

    async def start_game(self, interaction: Interaction, lobby: Lobby):
        async with lobby.lock:
            if interaction.user.id != lobby.host_id:
                await interaction.response.send_message(embed=error_embed("Only the host can start"), ephemeral=True)
                return
            if lobby.game.phase != "lobby" or len(lobby.game.players) < MIN_PLAYERS:
                await interaction.response.send_message(embed=error_embed(f"You need at least {MIN_PLAYERS} players"), ephemeral=True)
                return
            lobby.game.start()
            await interaction.response.send_message(
                ":performing_arts: Roles are out! Everyone press **My role** to see yours (only you can see it).")
        asyncio.create_task(self.run(lobby))

    async def show_targets(self, interaction: Interaction, lobby: Lobby, voting: bool):
        game = lobby.game
        me = game.player(interaction.user.id)
        if me is None or not me.alive:
            await interaction.response.send_message(embed=error_embed("You aren't alive in this game"), ephemeral=True)
            return
        if not game.targets(me.id) and not voting:
            await interaction.response.send_message(embed=error_embed(
                "You have nothing to do tonight, go to sleep :sleeping:"), ephemeral=True)
            return
        view = View(timeout=NIGHT_SECONDS if not voting else DAY_SECONDS)
        view.add_item(TargetSelect(self, lobby, me.id, voting))
        await interaction.response.send_message("Who do you vote for?" if voting else ROLE_INFO[me.role],
                                                view=view, ephemeral=True)

    async def pick(self, interaction: Interaction, lobby: Lobby, target_id: int, voting: bool):
        async with lobby.lock:
            game = lobby.game
            result = game.vote(interaction.user.id, target_id) if voting else game.night_action(interaction.user.id, target_id)
            await interaction.response.send_message(result, ephemeral=True)
            self.check_ready(lobby)
            if voting:
                await self.redraw(lobby)  # shows who has voted

    def check_ready(self, lobby: Lobby):
        game = lobby.game
        if game.phase == "over" or (game.phase == "night" and game.night_done()) or (game.phase == "day" and game.day_done()):
            lobby.ready.set()

    async def run(self, lobby: Lobby):
        game = lobby.game
        while game.phase != "over":
            phase = game.phase
            seconds = NIGHT_SECONDS if phase == "night" else DAY_SECONDS
            lobby.deadline = int(time.time()) + seconds
            lobby.ready.clear()
            self.check_ready(lobby)  # e.g. nobody has a night action
            await self.redraw(lobby)
            try:
                await asyncio.wait_for(lobby.ready.wait(), seconds)
            except asyncio.TimeoutError:
                pass  # whoever didnt act just doesnt
            async with lobby.lock:
                if game.phase != phase:
                    continue  # someone leaving ended the game, or it got stopped
                lobby.idle = lobby.idle + 1 if game.nobody_acted() else 0
                if lobby.idle >= 2:
                    game.phase = "over"
                    game.log.append("Nobody's playing, game stopped")
                    continue
                game.resolve_night() if phase == "night" else game.resolve_day()
        await self.finish(lobby)

    async def finish(self, lobby: Lobby):
        if self.lobbies.get(lobby.channel_id) is not lobby:
            return  # already finished, e.g. /mafia end then the game loop noticing
        del self.lobbies[lobby.channel_id]
        lobby.deadline = None
        await self.redraw(lobby)
        lobby.view.stop()


async def setup(bot: commands.Bot):
    await bot.add_cog(MafiaCog(bot))
