from discord.ext import commands
from discord import app_commands, Interaction, Member, Embed
from discord.abc import Messageable

from database import database, Permission, MiscConfig

from utils.permissions import has_permission
from utils.embeds import success_embed

from modals.server_utils import WelcomeMsgForm

class ServerUtils(commands.GroupCog, name="server_utils", description="Server Utility Stuff."):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    @commands.Cog.listener()
    async def on_member_join(self, member: Member):
        server_config = await database.misc.get_by_id(member.guild.id)
        if server_config is None or server_config.welcome_msg is None:
            return
        
        welcome_msg = server_config.welcome_msg
        channel = member.guild.get_channel(welcome_msg.channel_id)
        # channel may have been deleted
        if not isinstance(channel, Messageable):
            return

        embed = Embed(
            title=welcome_msg.title,
            description=welcome_msg.content.replace("%ping", member.mention),
        )
        
        if welcome_msg.thumbnail_url:
            embed.set_thumbnail(url=welcome_msg.thumbnail_url)
        
        if welcome_msg.image_url:
            embed.set_image(url=welcome_msg.image_url)
            
        await channel.send(embed=embed)
        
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
        assert interaction.guild is not None
        server_fetch_data = await database.misc.get_by_id(interaction.guild.id)
        server_config = server_fetch_data or MiscConfig(_id=interaction.guild.id)
        if remove:
            if server_fetch_data is not None:
                server_config.welcome_msg = None
                await database.misc.update_by_id(server_config.id, server_config)
            await interaction.response.send_message(embed=success_embed("Removed welcome message."))
            return
        await interaction.response.send_modal(WelcomeMsgForm(welcome_msg=server_config.welcome_msg))

async def setup(bot: commands.Bot):
    await bot.add_cog(ServerUtils(bot))
