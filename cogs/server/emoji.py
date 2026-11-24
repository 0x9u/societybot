import re

from discord import app_commands, Attachment, HTTPException, Interaction, Message, PartialEmoji
from discord.ext import commands

from utils.categories import SERVER
from utils.embeds import error_embed, success_embed

CUSTOM_EMOJI = re.compile(r"<a?:\w{2,32}:\d{13,20}>")  # digits match what PartialEmoji.from_str accepts
VALID_NAME = re.compile(r"^\w{2,32}$")
MAX_AT_ONCE = 10
MAX_EMOJI_BYTES = 256 * 1024  # discord's limit
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def find_emojis(text: str) -> list[PartialEmoji]:
    seen = dict.fromkeys(CUSTOM_EMOJI.findall(text))  # pasting the same one twice only adds it once
    return [PartialEmoji.from_str(found) for found in seen]


def cdn_url(emoji: PartialEmoji) -> str:
    # ask by format, PartialEmoji.url can give animated webp which isnt safe to upload
    return f"https://cdn.discordapp.com/emojis/{emoji.id}.{'gif' if emoji.animated else 'png'}"


class Emoji(commands.GroupCog, name="emoji", description="copy emojis from other servers into this one",
            group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.steal_menu_command = app_commands.ContextMenu(name="Steal emojis", callback=self.steal_menu)
        bot.tree.add_command(self.steal_menu_command)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.steal_menu_command.name, type=self.steal_menu_command.type)

    async def steal(self, interaction: Interaction, text: str, name: str | None) -> None:
        guild = interaction.guild
        assert guild is not None
        emojis = find_emojis(text)
        if not emojis:
            await interaction.followup.send(embed=error_embed("no custom emoji there, discord's built-in ones can't be copied"))
            return
        if len(emojis) > MAX_AT_ONCE:
            await interaction.followup.send(embed=error_embed(f"max {MAX_AT_ONCE} at once"))
            return
        if name is not None and (len(emojis) > 1 or not VALID_NAME.match(name)):
            await interaction.followup.send(embed=error_embed(
                "a name only works with one emoji, and has to be 2-32 letters, numbers or underscores"))
            return

        added, failed = [], []
        used = {False: sum(not e.animated for e in guild.emojis), True: sum(e.animated for e in guild.emojis)}
        for emoji in emojis:
            if guild.get_emoji(emoji.id):  # type: ignore[arg-type]
                failed.append(f"`{emoji.name}`: already in this server")
            elif used[emoji.animated] >= guild.emoji_limit:
                failed.append(f"`{emoji.name}`: no {'animated' if emoji.animated else 'static'} emoji slots left")
            else:
                try:
                    image = await interaction.client.http.get_from_cdn(cdn_url(emoji))
                    created = await guild.create_custom_emoji(name=name or emoji.name, image=image,
                                                              reason=f"Added by {interaction.user} ({interaction.user.id})")
                except HTTPException as e:
                    failed.append(f"`{emoji.name}`: {e.text or 'discord refused it'}"[:200])
                    continue
                added.append(str(created))
                used[emoji.animated] += 1

        if added:
            text = f"added {' '.join(added)}" + ("\n\n**couldn't add:**\n" + "\n".join(failed) if failed else "")
            await interaction.followup.send(embed=success_embed(text[:4096]))
        else:
            await interaction.followup.send(embed=error_embed(("**couldn't add:**\n" + "\n".join(failed))[:4096]))

    @app_commands.command(name="steal", description="copy custom emojis from another server by pasting them")
    @app_commands.describe(emojis="paste up to 10 custom emojis", name="new name (only when adding one)")
    @app_commands.checks.has_permissions(manage_expressions=True)
    @app_commands.checks.bot_has_permissions(manage_expressions=True)
    @app_commands.guild_only()
    async def steal_command(self, interaction: Interaction, emojis: str, name: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.steal(interaction, emojis, name)

    @app_commands.default_permissions(manage_expressions=True)
    @app_commands.checks.has_permissions(manage_expressions=True)
    @app_commands.checks.bot_has_permissions(manage_expressions=True)
    @app_commands.guild_only()
    async def steal_menu(self, interaction: Interaction, message: Message):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reactions = " ".join(str(r.emoji) for r in message.reactions if r.is_custom_emoji())
        await self.steal(interaction, f"{message.content} {reactions}", None)

    @app_commands.command(name="upload", description="add an emoji from an image file")
    @app_commands.describe(image="png, jpg, gif or webp, 256 KB max", name="2-32 letters, numbers or underscores")
    @app_commands.checks.has_permissions(manage_expressions=True)
    @app_commands.checks.bot_has_permissions(manage_expressions=True)
    @app_commands.guild_only()
    async def upload(self, interaction: Interaction, image: Attachment, name: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not VALID_NAME.match(name):
            await interaction.followup.send(embed=error_embed("names have to be 2-32 letters, numbers or underscores"))
            return
        if image.content_type not in IMAGE_TYPES or image.size > MAX_EMOJI_BYTES:
            await interaction.followup.send(embed=error_embed("needs to be a png, jpg, gif or webp, 256 KB max"))
            return
        try:
            created = await interaction.guild.create_custom_emoji(
                name=name, image=await image.read(), reason=f"Added by {interaction.user} ({interaction.user.id})")
        except HTTPException as e:
            await interaction.followup.send(embed=error_embed(f"discord refused it: {e.text}"[:4096]))
            return
        await interaction.followup.send(embed=success_embed(f"added {created}"))

    @app_commands.command(name="remove", description="delete a custom emoji from this server")
    @app_commands.describe(emoji="paste the emoji")
    @app_commands.checks.has_permissions(manage_expressions=True)
    @app_commands.checks.bot_has_permissions(manage_expressions=True)
    @app_commands.guild_only()
    async def remove(self, interaction: Interaction, emoji: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True, thinking=True)
        found = find_emojis(emoji)
        target = interaction.guild.get_emoji(found[0].id) if found else None  # type: ignore[arg-type]
        if target is None:
            await interaction.followup.send(embed=error_embed("that's not an emoji from this server"))
            return
        name = target.name
        try:
            await target.delete(reason=f"Removed by {interaction.user} ({interaction.user.id})")
        except HTTPException as e:
            await interaction.followup.send(embed=error_embed(f"discord refused it: {e.text}"[:4096]))
            return
        await interaction.followup.send(embed=success_embed(f"removed `{name}`"))


async def setup(bot: commands.Bot):
    await bot.add_cog(Emoji(bot))
