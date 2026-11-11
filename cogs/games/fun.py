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
    Color,
    PartialEmoji,
    NotFound,
    HTTPException,
    User
)

from PIL import Image
import io
import os

import aiohttp
import asyncio
from typing import TypedDict, Literal
import random
import re

from database import database
from utils.embeds import error_embed
from utils.games import memegen, bad_apple
from utils.games.memegen import MemeError, Picture, Slot

from views import Connect4View

_PETPET_RANGE = 10
_PETPET_FILES : list[Image.Image] = []
for i in range(_PETPET_RANGE):
   # converted now, Image.open is lazy and these are shared between render threads
   _PETPET_FILES.append(Image.open(os.path.join(os.path.dirname(__file__), "assets", "petpet", f"pet{i}.gif")).convert("RGBA"))

# an uploaded gif can have thousands of frames or huge dimensions
_PETPET_MAX_FRAMES = 100
_PETPET_MAX_PIXELS = 4096 * 4096

MENTION = re.compile(r"^\s*<@!?(\d+)>\s*$")
XKCD_COMIC_SECONDS = 30 * 24 * 60 * 60
XKCD_LATEST_SECONDS = 60 * 60
Text = app_commands.Range[str, 1, 200]
SLOT = "Some text, or a @user / custom emoji to put their picture there"
EIGHT_BALL = [
    "It is certain.", "It is decidedly so.", "Without a doubt.", "Yes, definitely.", "You may rely on it.",
    "As I see it, yes.", "Most likely.", "Outlook good.", "Yes.", "Signs point to yes.",
    "Reply hazy, try again.", "Ask again later.", "Better not tell you now.", "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.", "My reply is no.", "My sources say no.", "Outlook not so good.", "Very doubtful.",
]

def render_petpet(img_bytes: bytes, size: int) -> bytes:
    avatar_image = Image.open(io.BytesIO(img_bytes))
    if avatar_image.width * avatar_image.height > _PETPET_MAX_PIXELS:
        raise MemeError("That image is too big.")

    is_animated = getattr(avatar_image, "is_animated", False)
    n_frames = getattr(avatar_image, "n_frames", 1)

    gif_frames : list[Image.Image] = []

    # ensures all frames of animated avatar r played
    frames_to_play = max(_PETPET_RANGE, min(n_frames, _PETPET_MAX_FRAMES))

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
        hand_frame = _PETPET_FILES[hand_index].resize((size, size))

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

    return buffer.getvalue()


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
        self.bad_apple_channels: set[int | None] = set()  # one playback per channel, every frame is an edit

    @app_commands.command(name="petpet", description="Create a petpet gif.")
    @app_commands.describe(size="The size of the petpet",
                           user="The user to petpet",
                           no_server_pfp="Whether to use the user's default avatar",
                           attachment="The image to petpet")
    async def petpet(self, interaction: Interaction, size: Literal[64, 128, 256, 512] = 128, user: Member | None = None, no_server_pfp: bool = False, attachment: Attachment | None = None):
        await interaction.response.defer()
        
        img_bytes : bytes

        if attachment:
            if attachment.content_type and not attachment.content_type.startswith("image/"):
                await interaction.followup.send(embed=error_embed("Attachment must be an image"))
                return
                
            img_bytes = await attachment.read()
            
        else:
            target_user = user or interaction.user
            
            asset : Asset
            if no_server_pfp:
                asset = target_user.avatar or target_user.default_avatar
            else:
                asset = target_user.display_avatar
            
            img_bytes = await asset.with_size(size).read()

        try:
            data = await asyncio.to_thread(render_petpet, img_bytes, size)
        except MemeError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        except (OSError, Image.DecompressionBombError):  # OSError covers files pillow can't identify
            await interaction.followup.send(embed=error_embed("Couldn't read that image."))
            return

        try:
            await interaction.followup.send(file=File(io.BytesIO(data), filename="petpet.gif"))
        except HTTPException as e:
            if e.status != 413:
                raise
            await interaction.followup.send(embed=error_embed("That gif came out too big to upload, try a smaller size."))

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
        if latest_comic is None:
            await interaction.followup.send(embed=error_embed("There's no such comic."))
            return
        if current or comic is not None:
            await interaction.followup.send(
                embed=Fun.__create_xkcd_embed(latest_comic)
            )
            return
        
        number = random.randint(1, latest_comic["num"])
        chosen_comic = await Fun.__fetch_xkcd(number) or latest_comic  # 404 is famously missing
        await interaction.followup.send(
            embed=Fun.__create_xkcd_embed(chosen_comic)
        )
    
    @staticmethod
    async def __fetch_xkcd(number: int | None = None) -> XCKDComic | None:
        url = "https://xkcd.com/info.0.json" if number is None else f"https://xkcd.com/{number}/info.0.json"

        async def fetch() -> XCKDComic | None:
            async with aiohttp.ClientSession() as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None  # missing comics answer with an html 404 page
                    return await resp.json()
        return await database.cache.json(f"xkcd:{number or 'latest'}", XKCD_LATEST_SECONDS if number is None
                                         else XKCD_COMIC_SECONDS, fetch)
    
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

    # meme generators ported from the OwO bot

    @staticmethod
    async def picture(user: User | Member) -> Picture:
        return await user.display_avatar.with_format("png").with_size(128).read(), user.display_name

    async def slot(self, text: str | None) -> Slot | None:
        # a user mention or custom emoji typed into a text option becomes a picture, anything else stays text
        if text is None:
            return None
        if match := MENTION.match(text):
            try:
                return await self.picture(await self.bot.fetch_user(int(match[1])))
            except NotFound:
                raise MemeError("That user doesn't exist.")
        emoji = PartialEmoji.from_str(text.strip())
        if emoji.id:
            async with aiohttp.ClientSession() as session, session.get(emoji.url) as response:
                if response.status != 200:
                    raise MemeError("That emoji couldn't be fetched.")
                return await response.read(), emoji.name
        return text

    async def meme(self, interaction: Interaction, render, *args, text_only: tuple[int, ...] = (),
                   filename: str = "meme.png", content: str | None = None):
        # text_only: positions that stay text even when they look like a mention or emoji
        if not interaction.response.is_done():  # eject and emergency defer before fetching the avatar
            await interaction.response.defer()
        try:
            slots = [arg if i in text_only or not isinstance(arg, str) else await self.slot(arg)
                     for i, arg in enumerate(args)]
            data = await asyncio.to_thread(render, *slots)
        except MemeError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        await interaction.followup.send(content, file=File(io.BytesIO(data), filename))  # pyright: ignore[reportArgumentType]  # None sends no text

    @app_commands.command(description="Comrade cat declares your text the property of the people.")
    async def communism(self, interaction: Interaction, text: Text):
        await self.meme(interaction, memegen.communism, text, text_only=(0,))

    @app_commands.command(description="Drake turns his nose up at the top line and vibes with the bottom one.")
    @app_commands.describe(top=SLOT, bottom=SLOT)
    async def drake(self, interaction: Interaction, top: Text, bottom: Text):
        await self.meme(interaction, memegen.drake, top, bottom)

    @app_commands.command(description="The boyfriend who can't keep his eyes where they belong.")
    @app_commands.describe(girlfriend=SLOT, woman=SLOT, boyfriend=SLOT)
    async def distracted(self, interaction: Interaction, girlfriend: Text, woman: Text, boyfriend: Text | None = None):
        await self.meme(interaction, memegen.distracted, girlfriend, woman, boyfriend)

    @app_commands.command(description="A deal only one side is happy with.")
    @app_commands.describe(left=SLOT, right=SLOT, who="The one making the offer: " + SLOT)
    async def tradeoffer(self, interaction: Interaction, left: Text, right: Text, who: Text | None = None):
        await self.meme(interaction, memegen.tradeoffer, left, right, who)

    @app_commands.command(description="The butterfly guy confidently misidentifies something.")
    @app_commands.describe(bottom="The caption at the bottom", butterfly=SLOT, person=SLOT)
    async def isthisa(self, interaction: Interaction, bottom: Text, butterfly: Text | None = None,
                      person: Text | None = None):
        await self.meme(interaction, memegen.isthisa, bottom, butterfly, person, text_only=(0,))

    @app_commands.command(description="This bad boy can fit so much of whatever you type.")
    @app_commands.describe(text="What the salesman is bragging about", picture="A @user or custom emoji to sell instead of the car")
    async def slapcar(self, interaction: Interaction, text: Text, picture: str | None = None):
        await self.meme(interaction, memegen.slapcar, text, picture, text_only=(0,))

    @app_commands.command(description="SpOnGeBoB rEpEaTs wHaT yOu sAiD.")
    async def spongebob(self, interaction: Interaction, text: Text):
        await self.meme(interaction, memegen.spongebob, text, text_only=(0,))

    @app_commands.command(description="Vote someone out the airlock.")
    @app_commands.describe(user="Who goes out the airlock (default: you)")
    async def eject(self, interaction: Interaction, user: User | None = None):
        target = user or interaction.user
        await interaction.response.defer()
        await self.meme(interaction, memegen.eject, await self.picture(target), filename="eject.gif",
                        content=f":flying_saucer: **{interaction.user.display_name}** shoved {target.display_name} out the airlock")

    @app_commands.command(description="Slam the button and drag everyone to the table.")
    async def emergency(self, interaction: Interaction):
        await interaction.response.defer()
        await self.meme(interaction, memegen.emergency, await self.picture(interaction.user), filename="emergency.gif",
                        content=f":red_circle: **{interaction.user.display_name}** slammed the button, everyone to the table!")

    @app_commands.command(name="8ball", description="Ask the magic 8 ball a yes or no question.")
    @app_commands.describe(question="What you want to know")
    async def eightball(self, interaction: Interaction, question: Text):
        await interaction.response.send_message(embed=Embed(
            title=":8ball: Magic 8 Ball", color=Color.dark_purple(),
            description=f"**{interaction.user.display_name}:** {question}\n\n{random.choice(EIGHT_BALL)}"))

    @app_commands.command(name="badapple", description="Play Bad Apple!! in ASCII.")
    async def badapple(self, interaction: Interaction):
        channel = interaction.channel_id
        if not bad_apple.GIF.exists():
            await interaction.response.send_message(embed=error_embed("Bad Apple isn't set up on this bot."), ephemeral=True)
            return
        if channel in self.bad_apple_channels:
            await interaction.response.send_message(embed=error_embed("Bad Apple is already playing here."), ephemeral=True)
            return
        self.bad_apple_channels.add(channel)
        try:
            await interaction.response.send_message(":apple: Loading Bad Apple!!...")
            for frame in await asyncio.to_thread(bad_apple.frames):
                await interaction.edit_original_response(content=f"```\n{frame}\n```")
                await asyncio.sleep(bad_apple.FRAME_SECONDS)
        finally:
            self.bad_apple_channels.discard(channel)


    
async def setup(bot: commands.Bot):
    await bot.add_cog(Fun(bot))
