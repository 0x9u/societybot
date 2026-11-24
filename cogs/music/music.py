from discord.ext import commands
from utils.categories import MUSIC
from discord import app_commands, Interaction, TextChannel, Guild, Member, VoiceState, Color

from typing import cast

import asyncio

import aiohttp

import wavelink

from utils.embeds import error_embed, fail_embed, success_embed

from views import PaginationView, PageGenerator, Page
from utils.music.lyrics import search_query, fetch_lyrics
from cogs.server.help import chunk_lines

EMPTY_CHANNEL_TIMEOUT = 10 * 60

LOOP_MESSAGES = {
    wavelink.QueueMode.loop: "looping the current song",
    wavelink.QueueMode.loop_all: "looping the queue",
    wavelink.QueueMode.normal: "looping off",
}

@app_commands.guild_only()
class Music(commands.GroupCog, name="music", description="play music in vc", group_extras={"category": MUSIC}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.leave_tasks: dict[int, asyncio.Task] = {}

    async def cog_unload(self):
        for task in self.leave_tasks.values():
            task.cancel()
        self.leave_tasks.clear()

    async def interaction_check(self, interaction: Interaction) -> bool:
        # controls change everyone's session so only listeners can use them
        if interaction.command is None or interaction.command.name not in {"skip", "pause", "loop", "remove", "stop"}:
            return True
        player = self.get_player(interaction)
        voice = getattr(interaction.user, "voice", None)
        if player and player.channel and (voice is None or voice.channel != player.channel):
            raise app_commands.CheckFailure("join the bot's vc first")
        return True

    def get_player(self, interaction: Interaction) -> wavelink.Player | None:
        assert interaction.guild is not None
        return cast(wavelink.Player | None, interaction.guild.voice_client)

    def is_alone(self, guild: Guild) -> bool:
        player = guild.voice_client
        return isinstance(player, wavelink.Player) and player.channel is not None \
            and all(member.bot for member in player.channel.members)

    async def leave_when_empty(self, guild: Guild):
        await asyncio.sleep(EMPTY_CHANNEL_TIMEOUT)
        self.leave_tasks.pop(guild.id, None)

        if not self.is_alone(guild):
            return

        player = cast(wavelink.Player, guild.voice_client)
        home = cast(TextChannel, getattr(player, "home", None))
        await player.disconnect()
        if home:
            await home.send(embed=success_embed(
                f"left vc, nobody was in it for {EMPTY_CHANNEL_TIMEOUT // 60} mins"))

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: Member, before: VoiceState, after: VoiceState):
        if before.channel == after.channel:
            return

        guild = member.guild
        alone = self.is_alone(guild)
        task = self.leave_tasks.get(guild.id)

        if alone and task is None:
            self.leave_tasks[guild.id] = asyncio.create_task(self.leave_when_empty(guild))
        elif not alone and task is not None:
            task.cancel()
            del self.leave_tasks[guild.id]

    @commands.Cog.listener()
    async def on_wavelink_track_exception(self, payload: wavelink.TrackExceptionEventPayload):
        home = cast(TextChannel, getattr(payload.player, "home", None))
        if home:
            await home.send(embed=fail_embed(f"couldn't play **{payload.track.title}**"))

    @app_commands.command(name="play", description="play a song")
    @app_commands.describe(query="song name or link",
                           after="queue spot to add it after (0 plays it next, default: end)")
    async def play(self, interaction: Interaction, query: str, after: app_commands.Range[int, 0] | None = None):
        await interaction.response.defer()

        if (not isinstance(interaction.user, Member) or not interaction.user.voice
                or not interaction.user.voice.channel):
            await interaction.followup.send(embed=error_embed("join a vc first"))
            return
        voice_channel = interaction.user.voice.channel

        player = self.get_player(interaction)

        queue_length = len(player.queue) if player else 0
        if after is not None and after > queue_length:
            await interaction.followup.send(embed=error_embed(f"only {queue_length} songs in the queue"))
            return

        if player is not None and player.channel.id != voice_channel.id:
            await interaction.followup.send(embed=error_embed("you need to be in the same vc as the bot"))
            return

        tracks = await wavelink.Playable.search(query)
        if not tracks:
            await interaction.followup.send(embed=fail_embed("no results"))
            return

        # NOTE: reread, another /music play may have connected during the search
        player = self.get_player(interaction)
        # only joins once theres something to play, nothing makes it leave a channel w/ people in it
        if player is None:
            player = await voice_channel.connect(cls=wavelink.Player)
            player.autoplay = wavelink.AutoPlayMode.partial
            # read back via getattr in the track event listeners
            setattr(player, "home", interaction.channel)

        if isinstance(tracks, wavelink.Playlist):
            added = list(tracks)
            msg = f"added playlist **{tracks.name}** ({len(tracks)} tracks)"
        else:
            added = [tracks[0]]
            msg = f"queued **{tracks[0].title}**"

        if after is None:
            await player.queue.put_wait(added)
        else:
            for offset, track in enumerate(added):
                player.queue.put_at(after + offset, track)
            msg += " to play next" if after == 0 else f" after #{after}"

        await interaction.followup.send(embed=success_embed(msg))

        # NOTE: current is set before plays first await so a 2nd /music play sees it, playing also needs
        # the voice handshake done and would let both start (replace=True drops the 1st track)
        if player.current is None:
            await player.play(player.queue.get())
    
    @app_commands.command(name="skip", description="skip the current song")
    async def skip(self, interaction: Interaction):
        player = self.get_player(interaction)
        if not player or not player.current:
            await interaction.response.send_message(embed=error_embed("nothing's playing"), ephemeral=True)
            return
        await player.skip(force=True)
        await interaction.response.send_message(embed=success_embed("skipped"))

    @app_commands.command(name="pause", description="pause or resume")
    async def pause(self, interaction: Interaction):
        player = self.get_player(interaction)
        if not player:
            await interaction.response.send_message(embed=error_embed("nothing's playing"), ephemeral=True)
            return
        await player.pause(not player.paused)
        await interaction.response.send_message(embed=success_embed("paused" if player.paused else "resumed"))

    @app_commands.command(name="loop", description="loop the current song or the whole queue")
    @app_commands.describe(mode="what to loop")
    @app_commands.choices(mode=[
        app_commands.Choice(name="song", value="loop"),
        app_commands.Choice(name="queue", value="loop_all"),
        app_commands.Choice(name="off", value="normal"),
    ])
    async def loop(self, interaction: Interaction, mode: app_commands.Choice[str]):
        player = self.get_player(interaction)
        if not player:
            await interaction.response.send_message(embed=error_embed("nothing's playing"), ephemeral=True)
            return
        player.queue.mode = wavelink.QueueMode[mode.value]
        await interaction.response.send_message(embed=success_embed(LOOP_MESSAGES[player.queue.mode]))

    @app_commands.command(name="remove", description="remove a song from the queue")
    @app_commands.describe(position="its number in /music queue")
    async def remove(self, interaction: Interaction, position: app_commands.Range[int, 1]):
        player = self.get_player(interaction)
        if not player or player.queue.is_empty:
            await interaction.response.send_message(embed=error_embed("queue is empty"), ephemeral=True)
            return
        if position > len(player.queue):
            await interaction.response.send_message(
                embed=error_embed(f"only {len(player.queue)} songs in the queue"), ephemeral=True)
            return
        track = player.queue.peek(position - 1)
        player.queue.delete(position - 1)
        await interaction.response.send_message(embed=success_embed(f"removed **{track.title}**"))

    @app_commands.command(name="stop", description="stop and leave vc")
    async def stop(self, interaction: Interaction):
        player = self.get_player(interaction)
        if not player:
            await interaction.response.send_message(embed=error_embed("i'm not in a vc"), ephemeral=True)
            return
        await player.disconnect()
        await interaction.response.send_message(embed=success_embed("left vc"))

    @app_commands.command(name="queue", description="show the queue")
    async def queue(self, interaction: Interaction):
        await interaction.response.defer()
        
        player = self.get_player(interaction)
        if not player or (not player.current and player.queue.is_empty):
            await interaction.followup.send(embed=error_embed("nothing's playing"))  # defer above was public
            return
        
        upcoming = list(player.queue)
                
        async def page_generator() -> PageGenerator:
            for i, track in enumerate(upcoming, start=1):
                yield Page(name=f"#{i} {track.title}", value=f" `{Music.__timestamp_fmt(track.length)}`")
        current = player.current
        # current can be None while songs still queued
        description = (f"**now playing:** {current.title} "
                       f"`{Music.__timestamp_fmt(player.position)} / {Music.__timestamp_fmt(current.length)}`\n"
                       if current else "**now playing:** nothing\n")
        if player.queue.mode is not wavelink.QueueMode.normal:
            description += f"{LOOP_MESSAGES[player.queue.mode]}\n"
        description += f"**queued:** {len(upcoming)} tracks | {Music.__timestamp_fmt(sum(t.length for t in upcoming))} total\n"
        if upcoming:
            description += "**up next:**"
        else:
            description += "queue is empty"
        
        view = await PaginationView.create(
            interaction, page_generator(), title="Queue",
            description=description,
            no_results_msg=description,
            no_results_color=Color.blue(),
            color=Color.blue()
        )
        await view.wait()

    @app_commands.command(name="lyrics", description="lyrics for the current song or a search")
    @app_commands.describe(query="song to search for (default: what's playing)")
    async def lyrics(self, interaction: Interaction, query: str | None = None):
        await interaction.response.defer()
        if query is None:
            player = self.get_player(interaction)
            if not player or not player.current:
                await interaction.followup.send(embed=error_embed("nothing's playing, give me a song to search for"))
                return
            query = search_query(player.current.title, player.current.author)

        try:
            found = await fetch_lyrics(query)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await interaction.followup.send(embed=error_embed("couldn't reach the lyrics site, try again later"))
            return
        if found is None:
            await interaction.followup.send(embed=error_embed(f"no lyrics found for **{query}**"))
            return
        song, artist, text = found

        async def page_generator() -> PageGenerator:
            for chunk in chunk_lines(text.splitlines(), 1000):
                if chunk.strip():
                    yield Page(name="​", value=chunk)

        view = await PaginationView.create(
            interaction, page_generator(), title=f"{song} - {artist}"[:256],
            description="lyrics from LRCLIB", color=Color.blue(), items_per_page=3
        )
        await view.wait()

    @staticmethod
    def __timestamp_fmt(ms: int) -> str:
        seconds = ms // 1000
        m, s = divmod(seconds, 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"

async def setup(bot: commands.Bot):
    await bot.add_cog(Music(bot))
