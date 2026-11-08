from discord.ext import commands, tasks
from utils.categories import SERVER
from discord import (app_commands, Interaction, Member, Embed, Role, Message, PartialEmoji, RawReactionActionEvent, Forbidden, HTTPException, NotFound, Color, TextChannel,
                     AllowedMentions, TextStyle, MessageType)
from discord.abc import Messageable
from discord.ui import Modal, TextInput

import colorsys
import logging
import time

from database import database, Permission, MiscConfig
from database.misc import RoleMenu

from utils.permissions import has_permission
from utils.server.antinuke import DANGEROUS_PERMISSIONS
from utils.embeds import success_embed, error_embed

from modals.server_utils import WelcomeMsgForm
from modals.server_utils.welcome_msg_form import is_valid_url

ANNOUNCER_NAME = "Announcements"
# the webhook the bot made in a channel is found again by this name
WEBHOOK_NAME = "femboysocbot announcer"


class AnnounceForm(Modal, title="Announcement"):
    heading = TextInput(label="Title (optional)", max_length=256, required=False)
    content = TextInput(label="Message", style=TextStyle.paragraph, max_length=4000)
    image = TextInput(label="Image URL (optional)", required=False, max_length=500)

    def __init__(self):
        super().__init__(timeout=900)  # announce waits on this, closing a modal sends no event
        self.submit_interaction: Interaction | None = None

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer(ephemeral=True)
        self.stop()

def rainbow_colour(hour: int) -> Color:
    # a full trip round the colour wheel every day, one step an hour
    r, g, b = colorsys.hsv_to_rgb((hour % RAINBOW_STEPS) / RAINBOW_STEPS, 0.75, 1.0)
    return Color.from_rgb(int(r * 255), int(g * 255), int(b * 255))

RAINBOW_STEPS = 24

class ServerUtils(commands.GroupCog, name="server_utils", description="Server Utility Stuff.", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # guild id -> honeypot channel id (None when off), filled on first message so most messages skip the db
        self.honeypots: dict[int, int | None] = {}

    async def cog_load(self):
        self.recolour_rainbow_roles.start()

    async def cog_unload(self):
        self.recolour_rainbow_roles.cancel()

    @tasks.loop(hours=1)
    async def recolour_rainbow_roles(self):
        colour = rainbow_colour(int(time.time() // 3600))
        try:
            rainbow_roles = await database.misc.rainbow_roles()
        except Exception:
            logging.exception("Couldn't load rainbow roles")  # a raised error would stop the loop for good
            return
        for guild_id, role_id in rainbow_roles:
            guild = self.bot.get_guild(guild_id)
            role = guild.get_role(role_id) if guild else None
            if role is None:
                continue
            try:
                await role.edit(colour=colour, reason="Rainbow role")
            except (Forbidden, HTTPException):
                logging.warning(f"Couldn't recolour rainbow role {role_id} in {guild_id}")

    @recolour_rainbow_roles.before_loop
    async def before_rainbow(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="rainbow_role", description="Make a role change colour every hour (leave empty to stop).",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def rainbow_role(self, interaction: Interaction, role: Role | None = None):
        assert interaction.guild is not None
        if role is None:
            await database.misc.set_rainbow_role(interaction.guild.id, None)
            await interaction.response.send_message(embed=success_embed("Rainbow role turned off."))
            return
        if not role.is_assignable():
            await interaction.response.send_message(embed=error_embed(
                "I can't edit that role, it must be below my highest role."), ephemeral=True)
            return
        await database.misc.set_rainbow_role(interaction.guild.id, role.id)
        await role.edit(colour=rainbow_colour(int(time.time() // 3600)), reason="Rainbow role")
        await interaction.response.send_message(embed=success_embed(
            f":rainbow: {role.mention} will change colour every hour."))

    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        await self.send_member_msg(member, leave=False)

    @commands.Cog.listener()
    async def on_member_remove(self, member: Member):
        await self.send_member_msg(member, leave=True)

    @staticmethod
    async def send_member_msg(member: Member, leave: bool):
        server_config = await database.misc.get_by_id(member.guild.id)
        msg = server_config and (server_config.leave_msg if leave else server_config.welcome_msg)
        if not msg:
            return

        channel = member.guild.get_channel(msg.channel_id)
        # channel may have been deleted
        if not isinstance(channel, Messageable):
            return

        embed = Embed(
            title=msg.title,
            description=msg.content.replace("%ping", member.mention).replace("%name", member.display_name)[:4096],
        )

        if msg.thumbnail_url:
            embed.set_thumbnail(url=msg.thumbnail_url)

        if msg.image_url:
            embed.set_image(url=msg.image_url)

        await channel.send(embed=embed)

    @app_commands.command(name="honeypot", description="Pick a channel that bans anyone who posts in it (leave empty to turn off).",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(channel="Spam bots post everywhere, real members read the warning and stay out")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def honeypot(self, interaction: Interaction, channel: TextChannel | None = None):
        assert interaction.guild is not None
        if channel is None:
            await database.misc.set_honeypot(interaction.guild.id, None)
            self.honeypots[interaction.guild.id] = None
            await interaction.response.send_message(embed=success_embed("Honeypot turned off."), ephemeral=True)
            return
        perms = channel.permissions_for(interaction.guild.me)
        if not (perms.send_messages and interaction.guild.me.guild_permissions.ban_members):
            await interaction.response.send_message(embed=error_embed(
                f"I need **Ban Members** and to be able to post in {channel.mention}."), ephemeral=True)
            return
        await database.misc.set_honeypot(interaction.guild.id, channel.id)
        self.honeypots[interaction.guild.id] = channel.id
        await channel.send(embed=Embed(title=":no_entry_sign: Do not post in this channel", color=Color.red(),
                                       description="This channel catches spam bots. **Anyone who posts here is banned "
                                                   "automatically.** If you're a real person, just ignore it."))
        await interaction.response.send_message(embed=success_embed(
            f"{channel.mention} is now a honeypot. Admins and anyone with Manage Messages can still post there."),
            ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: Message):
        guild = message.guild
        if guild is None or message.author.bot or not isinstance(message.author, Member):
            return
        if guild.id not in self.honeypots:
            config = await database.misc.get_by_id(guild.id)
            self.honeypots[guild.id] = config.honeypot_channel_id if config else None
        if message.channel.id != self.honeypots[guild.id] or is_trusted(message.author, message.channel):
            return
        # join, boost and pin notices have the member as their author
        if message.type not in (MessageType.default, MessageType.reply):
            return
        if await self.bot.is_owner(message.author):
            return
        try:
            # their last hour of messages goes too, spam bots post in other channels first
            await message.author.ban(reason="Posted in the honeypot channel (spam bot check)",
                                     delete_message_seconds=60 * 60)
        except (Forbidden, HTTPException):
            logging.warning(f"Couldn't ban {message.author.id} from the honeypot in {guild.id}, check my role position")

    @app_commands.command(name="level_up_cards", description="Post a picture when someone levels up (off by default).",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def level_up_cards(self, interaction: Interaction, enabled: bool):
        assert interaction.guild is not None
        await database.misc.set_level_up_cards(interaction.guild.id, enabled)
        await interaction.response.send_message(
            embed=success_embed(f"Level up cards are now {'on' if enabled else 'off'}."), ephemeral=True)

    @app_commands.command(name="announce_config", description="Set the name and picture announcements are posted with.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(name="Name shown on announcements (Default: Announcements)",
                           avatar_url="Picture shown on announcements, a https:// image link")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def announce_config(self, interaction: Interaction, name: app_commands.Range[str, 1, 80] | None = None,
                              avatar_url: str | None = None):
        assert interaction.guild is not None
        if avatar_url and not is_valid_url(avatar_url):
            await interaction.response.send_message(embed=error_embed("The avatar must be a http(s) link."), ephemeral=True)
            return
        # discord rejects webhook names containing these
        if name and ("discord" in name.lower() or "clyde" in name.lower()):
            await interaction.response.send_message(embed=error_embed("Webhook names can't contain 'discord' or 'clyde'."),
                                                    ephemeral=True)
            return
        await database.misc.set_announcer(interaction.guild.id, name, avatar_url)
        embed = success_embed(f"Announcements will be posted as **{name or ANNOUNCER_NAME}**.")
        if avatar_url:
            embed.set_thumbnail(url=avatar_url)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="announce", description="Post an announcement in a channel through a webhook.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(channel="Where to post it", ping="Who to ping with it")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def announce(self, interaction: Interaction, channel: TextChannel, ping: Role | None = None):
        assert interaction.guild is not None and isinstance(interaction.user, Member)
        if not channel.permissions_for(interaction.guild.me).manage_webhooks:
            await interaction.response.send_message(embed=error_embed(f"I need **Manage Webhooks** in {channel.mention}."),
                                                    ephemeral=True)
            return
        form = AnnounceForm()
        await interaction.response.send_modal(form)
        if await form.wait() or form.submit_interaction is None:
            return
        reply = form.submit_interaction
        image = form.image.value.strip()
        if image and not is_valid_url(image):
            await reply.followup.send(embed=error_embed("The image must be a http(s) link."), ephemeral=True)
            return

        config = await database.misc.get_by_id(interaction.guild.id) or MiscConfig(_id=interaction.guild.id)
        embed = Embed(title=form.heading.value or None, description=form.content.value, color=Color.blurple())
        if image:
            embed.set_image(url=image)
        # only ping what the person announcing is allowed to ping themselves
        can_ping = ping is not None and (ping.mentionable or channel.permissions_for(interaction.user).mention_everyone)
        try:
            webhooks = await channel.webhooks()
            webhook = next((w for w in webhooks if w.name == WEBHOOK_NAME and w.user == interaction.guild.me), None) \
                or await channel.create_webhook(name=WEBHOOK_NAME, reason=f"Announcements, set up by {interaction.user}")
            await webhook.send(content=ping.mention if can_ping and ping else None, embed=embed,  # pyright: ignore[reportArgumentType]  # None sends no text
                               username=config.announce_name or ANNOUNCER_NAME,
                               avatar_url=config.announce_avatar_url or None,
                               allowed_mentions=AllowedMentions(everyone=False, users=False,
                                                                roles=[ping] if can_ping and ping else False))
        except (Forbidden, HTTPException) as e:
            await reply.followup.send(embed=error_embed(f"Discord refused the announcement: {e}"), ephemeral=True)
            return
        note = "" if can_ping or ping is None else f"\n(Didn't ping {ping.mention}, you aren't allowed to ping it.)"
        await reply.followup.send(embed=success_embed(f"Announced in {channel.mention}.{note}"), ephemeral=True)

    @app_commands.command(
        name="set_welcome_msg",
        description="Sets the welcome message.",
        extras={
            "permission" : Permission.SERVER_UTILS
        }
    )
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    @app_commands.describe(remove="Remove welcome message.")
    async def set_welcome_msg(self, interaction: Interaction, remove: bool = False):
        await self.set_member_msg(interaction, remove, leave=False)

    @app_commands.command(
        name="set_leave_msg",
        description="Sets the message posted when someone leaves.",
        extras={
            "permission" : Permission.SERVER_UTILS
        }
    )
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    @app_commands.describe(remove="Remove leave message.")
    async def set_leave_msg(self, interaction: Interaction, remove: bool = False):
        await self.set_member_msg(interaction, remove, leave=True)

    @staticmethod
    async def set_member_msg(interaction: Interaction, remove: bool, leave: bool):
        assert interaction.guild is not None
        kind = "leave" if leave else "welcome"
        if remove:
            await database.misc.set_welcome_msg(interaction.guild.id, None, f"{kind}_msg")
            await interaction.response.send_message(embed=success_embed(f"Removed {kind} message."))
            return
        server_config = await database.misc.get_by_id(interaction.guild.id) or MiscConfig(_id=interaction.guild.id)
        current = server_config.leave_msg if leave else server_config.welcome_msg
        await interaction.response.send_modal(WelcomeMsgForm(welcome_msg=current, leave=leave))

    @app_commands.command(name="role_menu_create", description="Post a role menu, members react to get roles.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def role_menu_create(self, interaction: Interaction, title: app_commands.Range[str, 1, 200]):
        assert interaction.guild is not None
        if not isinstance(interaction.channel, Messageable):
            await interaction.response.send_message(embed=error_embed("Can't send messages in this channel."), ephemeral=True)
            return
        menu = RoleMenu(channel_id=interaction.channel.id, title=title)
        message = await interaction.channel.send(embed=role_menu_embed(menu))
        await database.misc.create_role_menu(interaction.guild.id, message.id, menu)
        await interaction.response.send_message(embed=success_embed(
            f"Role menu posted. Add roles with `/server_utils role_menu_add message_id:{message.id}`."), ephemeral=True)

    @app_commands.command(name="role_menu_add", description="Add an emoji and role to a role menu.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(message_id="The role menu's message id", emoji="Emoji members react with")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def role_menu_add(self, interaction: Interaction, message_id: str, emoji: str, role: Role):
        assert interaction.guild is not None and isinstance(interaction.user, Member)
        await interaction.response.defer(ephemeral=True)

        # members get this role just by reacting, so no roles with power over the server
        if role.permissions.value & DANGEROUS_PERMISSIONS.value:
            await interaction.followup.send(embed=error_embed("Roles with admin or moderation permissions can't be in a role menu."))
            return
        if not role.is_assignable():
            await interaction.followup.send(embed=error_embed("I can't give that role, it must be below my highest role."))
            return
        if role >= interaction.user.top_role and interaction.user != interaction.guild.owner:
            await interaction.followup.send(embed=error_embed("You can only add roles below your highest role."))
            return

        menu, message = await self.fetch_role_menu(interaction.guild.id, message_id)
        if menu is None or message is None:
            await interaction.followup.send(embed=error_embed("Role menu not found, use the id of a message from `role_menu_create`."))
            return
        emoji = str(PartialEmoji.from_str(emoji.strip()))
        try:
            await message.add_reaction(emoji)
        except HTTPException:
            await interaction.followup.send(embed=error_embed("That isn't an emoji I can use."))
            return

        await database.misc.set_role_menu_role(interaction.guild.id, message.id, emoji, role.id)
        menu.roles[emoji] = role.id
        await message.edit(embed=role_menu_embed(menu))
        await interaction.followup.send(embed=success_embed(f"Reacting with {emoji} now gives {role.mention}."))

    @app_commands.command(name="role_menu_remove", description="Remove an emoji from a role menu.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(message_id="The role menu's message id", emoji="Emoji to remove")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def role_menu_remove(self, interaction: Interaction, message_id: str, emoji: str):
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        menu, message = await self.fetch_role_menu(interaction.guild.id, message_id)
        emoji = str(PartialEmoji.from_str(emoji.strip()))
        if menu is None or message is None or emoji not in menu.roles:
            await interaction.followup.send(embed=error_embed("That emoji isn't on that role menu."))
            return

        await database.misc.set_role_menu_role(interaction.guild.id, message.id, emoji, None)
        del menu.roles[emoji]
        await message.edit(embed=role_menu_embed(menu))
        try:
            await message.clear_reaction(emoji)
        except (Forbidden, HTTPException):
            logging.warning(f"Couldn't clear {emoji} from role menu {message.id}")
        await interaction.followup.send(embed=success_embed(f"Removed {emoji} from the role menu."))

    async def fetch_role_menu(self, guild_id: int, message_id: str) -> tuple[RoleMenu | None, Message | None]:
        config = await database.misc.get_by_id(guild_id)
        menu = config.role_menus.get(message_id.strip()) if config else None
        channel = self.bot.get_channel(menu.channel_id) if menu else None
        if menu is None or not isinstance(channel, Messageable):
            return None, None
        try:
            return menu, await channel.fetch_message(int(message_id))
        except (NotFound, ValueError):
            return None, None

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: RawReactionActionEvent):
        await self.toggle_menu_role(payload, add=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: RawReactionActionEvent):
        await self.toggle_menu_role(payload, add=False)

    async def toggle_menu_role(self, payload: RawReactionActionEvent, add: bool):
        if payload.guild_id is None or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        config = await database.misc.get_by_id(payload.guild_id)
        menu = config.role_menus.get(str(payload.message_id)) if config else None
        guild = self.bot.get_guild(payload.guild_id)
        if menu is None or guild is None or (role_id := menu.roles.get(str(payload.emoji))) is None:
            return
        role = guild.get_role(role_id)
        member = payload.member or guild.get_member(payload.user_id)
        if role is None or member is None or member.bot:
            return
        # it may have gained permissions since it was added to the menu
        if add and role.permissions.value & DANGEROUS_PERMISSIONS.value:
            logging.warning(f"Role menu role {role_id} in {payload.guild_id} has dangerous permissions, not giving it")
            return
        try:
            if add:
                await member.add_roles(role, reason="Role menu")
            else:
                await member.remove_roles(role, reason="Role menu")
        except (Forbidden, HTTPException):
            logging.warning(f"Couldn't update role menu role {role_id} in {payload.guild_id}")


def is_trusted(member: Member, channel) -> bool:
    # staff can post in the honeypot, e.g. to update the warning
    perms = channel.permissions_for(member)
    return perms.administrator or perms.manage_messages

def role_menu_embed(menu: RoleMenu) -> Embed:
    lines = "\n".join(f"{emoji} → <@&{role_id}>" for emoji, role_id in menu.roles.items())
    return Embed(title=menu.title, description=lines or "React below to get a role.", color=Color.blurple())


async def setup(bot: commands.Bot):
    await bot.add_cog(ServerUtils(bot))
