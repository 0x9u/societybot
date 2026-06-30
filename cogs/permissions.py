from discord.ext import commands
from discord import app_commands, Interaction, Role

from database import database, Permission, PermissionConfig

from utils.embeds import error_embed, success_embed
from views import PaginationView, Page, PageIterator

from utils.permissions import has_permission

class PermissionCog(commands.GroupCog, name="permissions"):
    def __init__(self, bot : commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="list", description="List all available permissions and what roles can use them.",
                          extras={"permission": Permission.PERMISSION})
    @has_permission(Permission.PERMISSION)
    async def list_permissions(self, interaction: Interaction):
        await interaction.response.defer()
        
        perms = await database.permissions.get_by_id(interaction.guild.id)
        
        if not perms or not perms.permissions:
            await interaction.followup.send(embed=error_embed("No permissions have been set up yet."))
            return

        async def page_generator() -> PageIterator:
            for perm_id, allowed_ids in perms.permissions.items():
                pingable_perm = interaction.guild.get_role(perm_id)

                perm_header = pingable_perm.name if pingable_perm else f"Deleted Permission ({perm_id})"

                mentions = []
                for auth_id in allowed_ids:
                    mentions.append(f"`{Permission(auth_id).name}`")

                yield Page(
                    name=f"Permissions for {perm_header}",
                    value=", ".join(mentions) if mentions else "No permissions set."
                )
                
        description = f"Available permissions: {', '.join([f'`{perm.name}`' for perm in Permission])}"

        await PaginationView.create(
            interaction,
            page_generator,
            title="Permissions",
            description=description
        )
    
    @app_commands.command(name="add", description="Add a role to the permitted list.",
                          extras={"permission": Permission.PERMISSION})
    @app_commands.describe(role="Role you want to permit to be mentioned by a role group.",
                           permission="Permission you want role to use.")
    @has_permission(Permission.PERMISSION)
    async def add(self, interaction: Interaction, role: Role, permission: Permission):
        await interaction.response.defer()

        guild = await database.permissions.get_by_id(interaction.guild.id) or PermissionConfig(id=interaction.guild.id)
        guild.permissions.setdefault(role.id, []).append(permission)

        await database.permissions.update_by_id(guild.id, guild, upsert=True)
        await interaction.followup.send(embed=success_embed(f"Added {permission.name} to the permitted list."))
    
    @app_commands.command(name="remove", description="Remove a role from the permitted list.",
                          extras={"permission": Permission.PERMISSION})
    @app_commands.describe(role="Role you want to disallow being mentioned by a role group.",
                           permission="Permission you want role to not use (permission needs to be in the permitted list).")
    @has_permission(Permission.PERMISSION)
    async def remove(self, interaction: Interaction, role: Role, permission: Permission):
        await interaction.response.defer()
        
        guild = await database.permissions.get_by_id(interaction.guild.id) or PermissionConfig(id=interaction.guild.id)
        if role.id not in guild.permissions:
            await interaction.followup.send(embed=error_embed(f"{role.mention} doesn't have any permissions."))
            return
        
        if permission not in guild.permissions[role.id]:
            await interaction.followup.send(embed=error_embed(f"{role.mention} doesn't have {permission.name} permission."))
            return
        
        guild.permissions[role.id].remove(permission)
        if not guild.permissions[role.id]:
            del guild.permissions[role.id]

        await database.permissions.update_by_id(guild.id, guild, upsert=True)
        await interaction.followup.send(embed=success_embed(f"Removed {permission.name} from the permitted list."))
    
    @app_commands.command(name="cull", description="Cull all permissions of a role (useful if a role is deleted).",
                          extras={"permission": Permission.PERMISSION})
    @app_commands.describe(role="Role you want to disallow being mentioned by a role group.")
    @has_permission(Permission.PERMISSION)
    async def cull(self, interaction: Interaction, role: Role):
        await interaction.response.defer()
        
        guild = await database.permissions.get_by_id(interaction.guild.id) or PermissionConfig(id=interaction.guild.id)
        if role.id not in guild.permissions:
            await interaction.followup.send(embed=error_embed(f"{role.mention} doesn't have any permissions."))
            return
        
        del guild.permissions[role.id]
        await database.permissions.update_by_id(guild.id, guild, upsert=True)
        
        await interaction.followup.send(embed=success_embed("Culled all permissions."))

async def setup(bot: commands.Bot):
    await bot.add_cog(PermissionCog(bot))
