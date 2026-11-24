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
from utils.games import memegen, bad_apple, memeapi
from utils.games.memegen import MemeError, Picture, Slot

from views import Connect4View

_PETPET_RANGE = 10
_PETPET_FILES : list[Image.Image] = []
for i in range(_PETPET_RANGE):
   # convert now, Image.open is lazy and these are shared between render threads
   _PETPET_FILES.append(Image.open(os.path.join(os.path.dirname(__file__), "assets", "petpet", f"pet{i}.gif")).convert("RGBA"))

# uploaded gif can have thousands of frames or huge dimensions
_PETPET_MAX_FRAMES = 30
_PETPET_MAX_PIXELS = 4096 * 4096

MENTION = re.compile(r"^\s*<@!?(\d+)>\s*$")
XKCD_COMIC_SECONDS = 30 * 24 * 60 * 60
XKCD_LATEST_SECONDS = 60 * 60
Text = app_commands.Range[str, 1, 200]
SLOT = "some text, or a @user / custom emoji to put their pic there"
EIGHT_BALL = [
    "it is certain", "100%", "no doubt", "yes, definitely", "you can count on it",
    "as i see it, yes", "most likely", "looking good", "yes", "signs point to yes",
    "hazy, try again", "ask again later", "better not tell you rn", "can't tell rn",
    "focus and ask again",
    "don't count on it", "nah", "my sources say no", "not looking good", "very doubtful",
]

def render_petpet(img_bytes: bytes, size: int) -> bytes:
    avatar_image = Image.open(io.BytesIO(img_bytes))
    if avatar_image.width * avatar_image.height > _PETPET_MAX_PIXELS:
        raise MemeError("that image is too big")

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

class Fun(commands.GroupCog, name="fun", description="fun stuff", group_extras={"category": GAMES}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.bad_apple_channels: set[int | None] = set()  # one playback per channel, every frame is an edit

    @app_commands.command(name="petpet", description="make a petpet gif")
    @app_commands.describe(size="gif size",
                           user="who to pet",
                           no_server_pfp="use their main pfp instead of the server one",
                           attachment="image to pet")
    async def petpet(self, interaction: Interaction, size: Literal[64, 128, 256, 512] = 128, user: Member | None = None, no_server_pfp: bool = False, attachment: Attachment | None = None):
        await interaction.response.defer()
        
        img_bytes : bytes

        if attachment:
            if attachment.content_type and not attachment.content_type.startswith("image/"):
                await interaction.followup.send(embed=error_embed("that's not an image"))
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
        except (OSError, Image.DecompressionBombError):  # OSError covers files pillow cant identify
            await interaction.followup.send(embed=error_embed("couldn't read that image"))
            return

        try:
            await interaction.followup.send(file=File(io.BytesIO(data), filename="petpet.gif"))
        except HTTPException as e:
            if e.status != 413:
                raise
            await interaction.followup.send(embed=error_embed("gif came out too big to upload, try a smaller size"))

    @app_commands.command(name="connect4", description="play connect 4")
    @app_commands.describe(opponent="who to play against")
    @app_commands.guild_only()
    async def connect4(self, interaction: Interaction, opponent: Member):
        await interaction.response.defer()
        
        user = interaction.user
        
        if opponent.bot:
            await interaction.followup.send(embed=error_embed("can't play against a bot"))
            return

        if user.id == opponent.id:
            await interaction.followup.send(embed=error_embed("can't play against yourself"))
            return        

        await Connect4View.create(user, opponent, interaction)
    
    @app_commands.command(name="xkcd", description="get an xkcd comic")
    @app_commands.describe(
        comic="comic number (default: random, unless current is set)",
        current="get the latest one")
    async def xkcd(self, interaction: Interaction, comic: int | None = None, current: bool = False):
        await interaction.response.defer()
        
        latest_comic = await Fun.__fetch_xkcd(comic)
        if latest_comic is None:
            await interaction.followup.send(embed=error_embed("that comic doesn't exist"))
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
                        return None  # missing comics give an html 404 page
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
        embed.set_author(name=f"xkcd #{data['num']}")
        embed.set_footer(text=f"{data['month']}/{data['year']}")
        return embed

    # meme generators ported from the OwO bot

    @staticmethod
    async def picture(user: User | Member) -> Picture:
        return await user.display_avatar.with_format("png").with_size(128).read(), user.display_name

    async def slot(self, text: str | None) -> Slot | None:
        # user mention or custom emoji in a text option becomes a picture, anything else stays text
        if text is None:
            return None
        if match := MENTION.match(text):
            try:
                return await self.picture(await self.bot.fetch_user(int(match[1])))
            except NotFound:
                raise MemeError("that user doesn't exist")
        emoji = PartialEmoji.from_str(text.strip())
        if emoji.id:
            async with aiohttp.ClientSession() as session, session.get(emoji.url) as response:
                if response.status != 200:
                    raise MemeError("couldn't get that emoji")
                return await response.read(), emoji.name
        return text

    async def meme(self, interaction: Interaction, render, *args, text_only: tuple[int, ...] = (),
                   filename: str = "meme.png", content: str | None = None):
        # text_only is positions that stay text even if they look like a mention or emoji
        if not interaction.response.is_done():  # eject and emergency defer before fetching avatar
            await interaction.response.defer()
        try:
            slots = [arg if i in text_only or not isinstance(arg, str) else await self.slot(arg)
                     for i, arg in enumerate(args)]
            data = await asyncio.to_thread(render, *slots)
        except MemeError as e:
            await interaction.followup.send(embed=error_embed(str(e)))
            return
        await interaction.followup.send(content, file=File(io.BytesIO(data), filename))  # pyright: ignore[reportArgumentType]  # None sends no text

    @app_commands.command(description="comrade cat declares your text property of the people")
    async def communism(self, interaction: Interaction, text: Text):
        await self.meme(interaction, memegen.communism, text, text_only=(0,))

    @app_commands.command(description="drake hates the top line and vibes with the bottom one")
    @app_commands.describe(top=SLOT, bottom=SLOT)
    async def drake(self, interaction: Interaction, top: Text, bottom: Text):
        await self.meme(interaction, memegen.drake, top, bottom)

    @app_commands.command(description="the boyfriend who can't keep his eyes to himself")
    @app_commands.describe(girlfriend=SLOT, woman=SLOT, boyfriend=SLOT)
    async def distracted(self, interaction: Interaction, girlfriend: Text, woman: Text, boyfriend: Text | None = None):
        await self.meme(interaction, memegen.distracted, girlfriend, woman, boyfriend)

    @app_commands.command(description="a deal only one side is happy with")
    @app_commands.describe(left=SLOT, right=SLOT, who="the one making the offer: " + SLOT)
    async def tradeoffer(self, interaction: Interaction, left: Text, right: Text, who: Text | None = None):
        await self.meme(interaction, memegen.tradeoffer, left, right, who)

    @app_commands.command(description="butterfly guy confidently gets it wrong")
    @app_commands.describe(bottom="caption at the bottom", butterfly=SLOT, person=SLOT)
    async def isthisa(self, interaction: Interaction, bottom: Text, butterfly: Text | None = None,
                      person: Text | None = None):
        await self.meme(interaction, memegen.isthisa, bottom, butterfly, person, text_only=(0,))

    @app_commands.command(description="this bad boy can fit so much of whatever you type")
    @app_commands.describe(text="what the salesman is bragging about", picture="a @user or custom emoji to sell instead of the car")
    async def slapcar(self, interaction: Interaction, text: Text, picture: str | None = None):
        await self.meme(interaction, memegen.slapcar, text, picture, text_only=(0,))

    @app_commands.command(description="SpOnGeBoB rEpEaTs wHaT you SaId")
    async def spongebob(self, interaction: Interaction, text: Text):
        await self.meme(interaction, memegen.spongebob, text, text_only=(0,))

    @app_commands.command(description="vote someone out the airlock")
    @app_commands.describe(user="who gets ejected (default: you)")
    async def eject(self, interaction: Interaction, user: User | None = None):
        target = user or interaction.user
        await interaction.response.defer()
        await self.meme(interaction, memegen.eject, await self.picture(target), filename="eject.gif",
                        content=f"**{interaction.user.display_name}** shoved {target.display_name} out the airlock")

    @app_commands.command(description="slam the button and drag everyone to the table")
    async def emergency(self, interaction: Interaction):
        await interaction.response.defer()
        await self.meme(interaction, memegen.emergency, await self.picture(interaction.user), filename="emergency.gif",
                        content=f"**{interaction.user.display_name}** slammed the button, everyone to the table")

    async def meme_templates(self) -> list[dict]:
        return await database.cache.json("memegen:templates", memeapi.TEMPLATES_SECONDS, memeapi.fetch_templates)

    async def template_autocomplete(self, interaction: Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            templates = await self.meme_templates()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return []
        return [app_commands.Choice(name=f"{t['name']} ({t['lines']} lines)"[:100], value=t["id"])
                for t in memeapi.matching(templates, current)[:25]]

    @app_commands.command(name="meme", description="make a meme from hundreds of templates")
    @app_commands.describe(template="search for a template", text="the meme's lines, split with | (like top | bottom)")
    @app_commands.autocomplete(template=template_autocomplete)
    async def meme_command(self, interaction: Interaction, template: str, text: app_commands.Range[str, 1, 300]):
        await interaction.response.defer()
        try:
            found = next((t for t in await self.meme_templates() if t["id"] == template), None)
            if found is None:
                await interaction.followup.send(embed=error_embed("no template called that, pick one from the list"))
                return
            data = await memeapi.fetch_image(memeapi.image_url(found["id"], text, found["lines"]))
        except (aiohttp.ClientError, asyncio.TimeoutError):
            data = None
        if data is None:
            await interaction.followup.send(embed=error_embed("the meme site is down, try again in a bit"))
            return
        await interaction.followup.send(file=File(io.BytesIO(data), f"{template}.png"))

    @app_commands.command(description="redact it like a released government file, text or the faces in a picture")
    @app_commands.describe(text="what gets blacked out", image="a picture to black out the faces in")
    async def redact(self, interaction: Interaction, text: Text | None = None, image: Attachment | None = None):
        if text is None and image is None:
            await interaction.response.send_message(embed=error_embed("give some text or an image"), ephemeral=True)
            return
        if image is not None and image.content_type and not image.content_type.startswith("image/"):
            await interaction.response.send_message(embed=error_embed("that's not an image"), ephemeral=True)
            return
        if text is not None:
            await self.meme(interaction, memegen.redacted, text, text_only=(0,), filename="redacted.png")
        if image is not None:
            if not interaction.response.is_done():
                await interaction.response.defer()
            await self.meme(interaction, memegen.redact_faces, await image.read(), filename="redacted_faces.png")

    @app_commands.command(description="render LaTeX math as an image")
    @app_commands.describe(expression="math mode LaTeX, like \\frac{a}{b} or e^{i\\pi} + 1 = 0")
    async def latex(self, interaction: Interaction, expression: app_commands.Range[str, 1, 1000]):
        await self.meme(interaction, memegen.latex, expression, text_only=(0,), filename="latex.png")

    @app_commands.command(name="8ball", description="ask the magic 8 ball a yes or no question")
    @app_commands.describe(question="what you wanna know")
    async def eightball(self, interaction: Interaction, question: Text):
        await interaction.response.send_message(embed=Embed(
            title="Magic 8 ball", color=Color.dark_purple(),
            description=f"**{interaction.user.display_name}:** {question}\n\n{random.choice(EIGHT_BALL)}"))

    @app_commands.command(name="badapple", description="play bad apple!! in ascii")
    async def badapple(self, interaction: Interaction):
        channel = interaction.channel_id
        if not bad_apple.GIF.exists():
            await interaction.response.send_message(embed=error_embed("bad apple isn't set up on this bot"), ephemeral=True)
            return
        if channel in self.bad_apple_channels:
            await interaction.response.send_message(embed=error_embed("bad apple is already playing here"), ephemeral=True)
            return
        self.bad_apple_channels.add(channel)
        try:
            await interaction.response.send_message("loading bad apple!!...")
            for frame in await asyncio.to_thread(bad_apple.frames):
                await interaction.edit_original_response(content=f"```\n{frame}\n```")
                await asyncio.sleep(bad_apple.FRAME_SECONDS)
        finally:
            self.bad_apple_channels.discard(channel)


    
async def setup(bot: commands.Bot):
    await bot.add_cog(Fun(bot))
