from discord.ext import commands
from discord import app_commands, Interaction

from collections import defaultdict, deque

import yt_dlp
import asyncio

from imageio_ffmpeg import get_ffmpeg_exe

from utils.embeds import fail_embed, success_embed

FFMPEG_PATH = get_ffmpeg_exe()

YDL_OPTIONS = {
    "format" : "bestaudio",
    "noplaylist" : True
}

FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn"
}

class Music(commands.GroupCog, name="music", description="Music commands"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # channel_id, song queue
        self.queue : defaultdict[int, tuple[int, deque[str]]] = defaultdict(default_factory=deque)
    
    @staticmethod
    def __play_audio_yt_url()
    
    @app_commands.command(name="play",
                          description="Play a song")
    @app_commands.describe(link="Youtube/Spotify link.")
    @app_commands.guild_only()
    async def play(self, interaction: Interaction, link: str):
        await interaction.response.defer()
        
        if interaction.user.voice is None:
            await interaction.followup.send(
                embed=fail_embed("You must be in a voice channel to use this command.")
            )
            return
        
        if not interaction.guild.voice_client:
            await interaction.user.voice.channel.connect()
        elif self.queue[interaction.guild.id][0] != interaction.user.voice.channel.id:
            await interaction.followup.send(
                embed=fail_embed("You must be in same voice channel as bot to use this command.")
            )
            return
        
        url, title = await asyncio.to_thread()

async def setup(bot: commands.Bot):
    await bot.add_cog(Music(bot))
