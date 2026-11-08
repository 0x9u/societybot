from discord.ext import commands
from utils.categories import SERVER
from discord import app_commands, Interaction, NotFound, Role, Member

from database import database, Permission

from utils.embeds import error_embed, success_embed
from views import PaginationView, Page, PageGenerator

from utils.permissions import has_permission

class PermissionCog(commands.GroupCog, name="permissions", group_extras={"category": SERVER}):
    def __init__(self, bot : commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="list", description="List all available permissions and what roles can use them.",
                          extras={"permission": Permission.PERMISSION})
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def list_permissions(self, interaction: Interaction):        
        await interaction.response.defer()
        assert interaction.guild is not None
        
        perms = await database.misc.get_by_id(interaction.guild.id)
        
        if not perms or not perms.permissions:
            await interaction.followup.send(embed=error_embed("No permissions have been set up yet."))
            return

        async def page_generator() -> PageGenerator:
            assert interaction.guild is not None
            
            for role_id, perm_list in perms.permissions.items():
                perm_header : str
                try: 
                    pingable_perm = await interaction.guild.fetch_role(int(role_id))
                    perm_header = pingable_perm.name
                except NotFound:
                    perm_header = f"Deleted Role ({role_id})"

                mentions = []
                for perm in perm_list:
                    mentions.append(f"`{Permission(perm).name}`")

                yield Page(
                    name=f"Permissions for {perm_header}",
                    value=", ".join(mentions) if mentions else "No permissions set."
                )
                
        description = f"Available permissions: {', '.join([f'`{perm.name}`' for perm in Permission])}"

        await PaginationView.create(
            interaction,
            page_generator(),
            title="Permissions",
            description=description
        )
    
    @app_commands.command(name="add", description="Add a role to the permitted list.",
                          extras={"permission": Permission.PERMISSION})
    @app_commands.describe(role="Role you want to give the permission to.",
                           permission="Permission you want role to use.")
    @app_commands.guild_only()
    @has_permission(Permission.PERMISSION)
    async def add(self, interaction: Interaction[commands.Bot], role: Role, permission: Permission):
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)
         
        await interaction.response.defer()
        
        is_owner = await interaction.client.is_owner(interaction.user)
        
        if not interaction.user.guild_permissions.administrator \
            and not is_owner \
                and permission == Permission.PERMISSION:
           await interaction.followup.send(embed=error_embed(f"You must be an administrator to add the `{permission.name}` permission to a role"))
           return
        
        await database.misc.add_permission_to_role(interaction.guild.id, role.id, permission)
        await interaction.followup.send(embed=success_embed(f"Added {permission.name} to the permitted list."))
    
    @app_commands.command(name="remove", description="Remove a role from the permitted list.",
                          extras={"permission": Permission.PERMISSION})
    @app_commands.describe(role="Role you want to remove the permission from.",
                           permission="Permission you want role to not use (permission needs to be in the permitted list).")
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def remove(self, interaction: Interaction[commands.Bot], role: Role, permission: Permission):
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)
        
        await interaction.response.defer()
        
        is_owner = await interaction.client.is_owner(interaction.user)
        
        if not interaction.user.guild_permissions.administrator \
            and not is_owner \
                and permission == Permission.PERMISSION:
            await interaction.followup.send(embed=error_embed(f"You must be an administrator to remove the `{permission.name}` permission from a role"))
            return
                
        if await database.misc.remove_permission_from_role(interaction.guild.id, role.id, permission):
            await interaction.followup.send(embed=success_embed(f"Removed {permission.name} from the permitted list."))
        else:
            await interaction.followup.send(embed=error_embed(f"{role.mention} doesn't have {permission.name} permission."))
    
    @app_commands.command(name="cull", description="Cull all permissions of all roles that no longer exist.",
                          extras={"permission": Permission.PERMISSION})
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def cull(self, interaction: Interaction[commands.Bot]):
        assert interaction.guild is not None
        
        await interaction.response.defer(thinking=True)
        
        guild = await database.misc.get_by_id(interaction.guild.id)
        if guild is None:
            await interaction.followup.send(embed=error_embed("Permissions are not setup."))
            return
        
        count = 0
        for role_id in guild.permissions.keys():
            try:
                await interaction.guild.fetch_role(int(role_id))
            except NotFound:
                # race condition is fine
                # if two commands run at same time then both will end up removing all deleted roles anyways
                count += 1
                await database.misc.cull_permissions_from_role(interaction.guild.id, int(role_id))
        
        await interaction.followup.send(embed=success_embed(f"Culled all permissions {count} role(s)."))

async def setup(bot: commands.Bot):
    await bot.add_cog(PermissionCog(bot))
