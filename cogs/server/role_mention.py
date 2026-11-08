from discord.ext import commands
from utils.categories import SERVER
from discord import app_commands, Interaction, Color, Role, AllowedMentions, Member
from discord.abc import Messageable

from utils.embeds import error_embed, success_embed
from utils.permissions import has_permission

from views import Page, PaginationView, PageGenerator

from database import database, Permission

class RoleMention(commands.GroupCog, name="role_mention", description="Role mention commands (basically ping permissions)", group_extras={"category": SERVER}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="add", description="Add a user or role to the permitted list",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(role="Role you want to permit to be mentioned by a role group.",
                           permitted_role="Role you want to allow to be able to ping that role.")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def add(self, interaction: Interaction, role: Role, permitted_role: Role):
        assert interaction.guild is not None
        await interaction.response.defer()
        
        await database.misc.add_permitted_role_id(interaction.guild.id, role.id, permitted_role.id)
        await interaction.followup.send(embed=success_embed(f"Added {permitted_role.mention} to the permitted list."))

    @app_commands.command(name="remove", description="Remove a user or role from the permitted list.",
                          extras={"permission": Permission.SERVER_UTILS})
    @app_commands.describe(role="Role you want to disallow being mentioned by a role group.",
                           permitted_role="Role you want to disallow being able to ping that role.")
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def remove(self, interaction: Interaction, role: Role, permitted_role: Role):
        assert interaction.guild is not None
        await interaction.response.defer()

        if await database.misc.remove_permitted_role_id(interaction.guild.id, role.id, permitted_role.id ):
            await interaction.followup.send(embed=success_embed(f"Removed {permitted_role.mention} from the permitted list."))
        else:
            await interaction.followup.send(embed=error_embed(f"{permitted_role.mention} isn't on the list."))

    @app_commands.command(name="list", description="List all roles and who is permitted to mention them.",
                          extras={"permission": Permission.SERVER_UTILS})
    @has_permission(Permission.SERVER_UTILS)
    @app_commands.guild_only()
    async def list_permissions(self, interaction: Interaction):
        assert interaction.guild is not None
        await interaction.response.defer()
        
        data = await database.misc.get_by_id(interaction.guild.id)
        
        if not data or not data.roles:
            await interaction.followup.send(embed=error_embed("No role permissions have been set up yet."))
            return

        async def page_generator() -> PageGenerator:
            assert interaction.guild is not None
            for role_id_str, allowed_ids in data.roles.items():
                role_id = int(role_id_str)
                pingable_role = interaction.guild.get_role(role_id)

                role_header = pingable_role.name if pingable_role else f"Deleted Role ({role_id})"

                mentions = []
                for auth_id in allowed_ids:
                    permitted_role = interaction.guild.get_role(auth_id) or interaction.guild.get_member(auth_id)
                    mentions.append(f"↳ {permitted_role.mention if permitted_role else f'`{auth_id}`'}")

                yield Page(
                    name=f"Permissions for {role_header}",
                    value="\n".join(mentions) if mentions else "No permissions set."
                )

        await PaginationView.create(
            interaction,
            page_generator(),
            title="Role Mention Permissions",
            color=Color.blue(),
            inline=False
        )        

    @app_commands.command(name="mention",
                          description="Mention a role if you have permission (works if you have manage roles permission).")
    @app_commands.describe(role="Role you want to mention.", message="message you want to send.")
    @app_commands.guild_only()
    async def mention(self, interaction: Interaction, role: Role, message: app_commands.Range[str, 1, 1900]):
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)
        assert isinstance(interaction.channel, Messageable)
        await interaction.response.defer()

        user_roles = interaction.user.roles

        role_mention = await database.misc.get_by_id(interaction.guild.id)
        if role_mention is None:
            await interaction.followup.send(embed=error_embed("You do not have permission to mention this role."))
            return
        
        allowed_ids = role_mention.roles.get(str(role.id), [])

        is_permitted = any(user_role.id in allowed_ids for user_role in user_roles)
        
        if is_permitted or interaction.user.guild_permissions.manage_roles:
            await interaction.channel.send(
                f"{role.mention}\n{message}\n-# Created by {interaction.user.mention}", 
                allowed_mentions=AllowedMentions(roles=[role], everyone=False, users=False)
            )
            await interaction.delete_original_response()
        else:
            await interaction.followup.send(embed=error_embed("You do not have permission to mention this role."))

async def setup(bot: commands.Bot):
    await bot.add_cog(RoleMention(bot))
