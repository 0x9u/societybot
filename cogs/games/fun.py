from discord.ext import commands
from utils.categories import GAMES
from discord import (
    app_commands,
    Interaction,
    Member,
    Attachment,
    File,
    Asset,
    Embed,
    Color
)

from PIL import Image
import io
import os

import aiohttp
from typing import TypedDict
import random

from utils.embeds import error_embed

from views import Connect4View

_PETPET_RANGE = 10
_PETPET_FILES : list[Image.Image] = []
for i in range(_PETPET_RANGE):
   _PETPET_FILES.append(Image.open(os.path.join(os.path.dirname(__file__), "assets", "petpet", f"pet{i}.gif")))

class XCKDComic(TypedDict):
    month: str
    num: int
    link: str
    year: str
    news: str
    safe_title: str
    transacript: str
    alt: str
    img: str
    title: str
    day: str

class Fun(commands.GroupCog, name="fun", description="Fun commands", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="petpet", description="Create a petpet gif.")
    @app_commands.describe(size="The size of the petpet",
                           user="The user to petpet",
                           no_server_pfp="Whether to use the user's default avatar",
                           attachment="The image to petpet")
    async def petpet(self, interaction: Interaction, size: int = 128, user: Member | None = None, no_server_pfp: bool = False, attachment: Attachment | None = None):
        await interaction.response.defer()
        
        avatar_image : Image.Image
        
        if attachment:
            if attachment.content_type and not attachment.content_type.startswith("image/"):
                await interaction.followup.send(embed=error_embed("Attachment must be an image"))
                return
                
            img_bytes = await attachment.read()
            avatar_image = Image.open(io.BytesIO(img_bytes))
            
        else:
            target_user = user or interaction.user
            
            asset : Asset
            if no_server_pfp:
                asset = target_user.avatar or target_user.default_avatar
            else:
                asset = target_user.display_avatar
            
            img_bytes = await asset.with_size(size).read()
            avatar_image = Image.open(io.BytesIO(img_bytes))
        
        is_animated = getattr(avatar_image, "is_animated", False)
        n_frames = getattr(avatar_image, "n_frames", 1)

        gif_frames : list[Image.Image] = []
        
        # ensures all frames of animated avatar r played
        frames_to_play = max(_PETPET_RANGE, n_frames)
        
        for i in range(frames_to_play):
            if is_animated:
                avatar_image.seek(i % n_frames)
            
            current_frame = avatar_image.convert("RGBA")
                        
            hand_index = i % _PETPET_RANGE
            
            canvas_image = Image.new(mode="RGBA", size=(size, size), color=(0, 0, 0, 0))
            
            # up for first 5 frames, then down for last 5
            j = hand_index if hand_index < _PETPET_RANGE / 2 else _PETPET_RANGE - hand_index
            
            width_factor = 0.8 + j * 0.02
            width = int(width_factor * size)
            
            height_factor = 0.8 - j * 0.05
            height = int(height_factor * size)
            
            offset_x = int((size - width) / 2)
            offset_y = size - height
            
            resized_avatar = current_frame.resize((width, height), Image.Resampling.LANCZOS)
            hand_frame = _PETPET_FILES[hand_index].convert("RGBA").resize((size, size))
            
            canvas_image.paste(resized_avatar, (offset_x, offset_y), mask=resized_avatar)
            canvas_image.paste(hand_frame, (0, 0), mask=hand_frame)
            
            gif_frames.append(canvas_image)
        
        buffer = io.BytesIO()

        gif_frames[0].save(
            buffer, 
            format="GIF", 
            save_all=True, 
            append_images=gif_frames[1:], 
            duration=20, # 50 fps
            loop=0, 
            disposal=2 # clears previous frame to prevent ghosting
        )
        
        buffer.seek(0)
        
        await interaction.followup.send(file=File(buffer, filename="petpet.gif"))

    @app_commands.command(name="connect4", description="Play a game of Connect 4.")
    @app_commands.describe(opponent="The user you want to play Connect 4 with.")
    @app_commands.guild_only()
    async def connect4(self, interaction: Interaction, opponent: Member):
        await interaction.response.defer()
        
        user = interaction.user
        
        if opponent.bot:
            await interaction.followup.send(embed=error_embed("You can't play Connect 4 with a bot."))
            return

        if user.id == opponent.id:
            await interaction.followup.send(embed=error_embed("You can't play Connect 4 with yourself."))
            return        

        await Connect4View.create(user, opponent, interaction)
    
    @app_commands.command(name="xkcd", description="Get a xkcd comic.")
    @app_commands.describe(
        comic="What comic to choose. If omitted and current is false, a random comic is retrieved.",
        current="Get the latest comic.")
    async def xkcd(self, interaction: Interaction, comic: int | None = None, current: bool = False):
        await interaction.response.defer()
        
        latest_comic = await Fun.__fetch_xkcd(comic)
        if current or comic is not None:
            await interaction.followup.send(
                embed=Fun.__create_xkcd_embed(latest_comic)
            )
            return
        
        number = random.randint(1, latest_comic["num"])
        chosen_comic = await Fun.__fetch_xkcd(number)
        await interaction.followup.send(
            embed=Fun.__create_xkcd_embed(chosen_comic)
        )
    
    @staticmethod
    async def __fetch_xkcd(number: int | None = None) -> XCKDComic:
        url = "https://xkcd.com/info.0.json" if number is None else f"https://xkcd.com/{number}/info.0.json"
        
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                return await resp.json()
    
    @staticmethod
    def __create_xkcd_embed(
        data: XCKDComic
        ):
        embed = Embed(
            color=Color.dark_grey(),
            title=data["title"],
            description=data["alt"]
        )
        embed.set_image(url=data["img"])
        embed.set_author(name=f"XKCD Comic #{data['num']}")
        embed.set_footer(text=f"{data['month']}/{data['year']}")
        return embed
    
async def setup(bot: commands.Bot):
    await bot.add_cog(Fun(bot))
