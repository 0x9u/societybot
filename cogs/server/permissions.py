from discord.ext import commands
from utils.categories import SERVER
from discord import app_commands, Interaction, Role, Member

from database import database, Permission

from utils.embeds import error_embed, success_embed
from views import PaginationView, Page, PageGenerator

from utils.permissions import has_permission, user_has_permission

async def may_change(interaction: Interaction[commands.Bot], permission: Permission, action: str,
                     removing: bool = False) -> bool:
    # admins can give anything, everyone else only what they have, and never PERMISSION itself
    # taking one away doesnt escalate anyone so that skips the have it yourself check
    assert isinstance(interaction.user, Member)
    if interaction.user.guild_permissions.administrator or await interaction.client.is_owner(interaction.user):
        return True
    if permission == Permission.PERMISSION:
        await interaction.followup.send(embed=error_embed(f"only admins can {action}"))
        return False
    if removing or await user_has_permission(interaction, permission):
        return True
    await interaction.followup.send(embed=error_embed(f"u need `{permission.name}` urself to {action}"))
    return False


class PermissionCog(commands.GroupCog, name="permissions", group_extras={"category": SERVER}):
    def __init__(self, bot : commands.Bot):
        self.bot = bot
    
    @app_commands.command(name="list", description="list the permissions and which roles have them")
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def list_permissions(self, interaction: Interaction):        
        await interaction.response.defer()
        assert interaction.guild is not None
        
        perms = await database.misc.get_by_id(interaction.guild.id)
        
        if not perms or not perms.permissions:
            await interaction.followup.send(embed=error_embed("no permissions set up yet"))
            return

        async def page_generator() -> PageGenerator:
            assert interaction.guild is not None
            
            for role_id, perm_list in perms.permissions.items():
                pingable_perm = interaction.guild.get_role(int(role_id))
                perm_header = pingable_perm.name if pingable_perm else f"deleted role ({role_id})"

                mentions = []
                for perm in perm_list:
                    mentions.append(f"`{Permission(perm).name}`")

                yield Page(
                    name=f"permissions for {perm_header}",
                    value=", ".join(mentions) if mentions else "none set"
                )
                
        description = f"available permissions: {', '.join([f'`{perm.name}`' for perm in Permission])}"

        await PaginationView.create(
            interaction,
            page_generator(),
            title="permissions",
            description=description
        )
    
    @app_commands.command(name="add", description="give a role a permission")
    @app_commands.describe(role="role to give the permission to",
                           permission="permission to give it")
    @app_commands.guild_only()
    @has_permission(Permission.PERMISSION)
    async def add(self, interaction: Interaction[commands.Bot], role: Role, permission: Permission):
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)
         
        await interaction.response.defer()
        
        if not await may_change(interaction, permission, f"add the `{permission.name}` permission to a role"):
            return
        
        await database.misc.add_permission_to_role(interaction.guild.id, role.id, permission)
        await interaction.followup.send(embed=success_embed(f"gave {role.mention} `{permission.name}`"))
    
    @app_commands.command(name="remove", description="take a permission off a role")
    @app_commands.describe(role="role to take the permission from",
                           permission="permission to take away (the role has to have it)")
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def remove(self, interaction: Interaction[commands.Bot], role: Role, permission: Permission):
        assert interaction.guild is not None
        assert isinstance(interaction.user, Member)
        
        await interaction.response.defer()
        
        if not await may_change(interaction, permission, f"remove the `{permission.name}` permission from a role",
                                removing=True):
            return
                
        if await database.misc.remove_permission_from_role(interaction.guild.id, role.id, permission):
            await interaction.followup.send(embed=success_embed(f"took `{permission.name}` off {role.mention}"))
        else:
            await interaction.followup.send(embed=error_embed(f"{role.mention} doesn't have `{permission.name}`"))
    
    @app_commands.command(name="cull", description="clear permissions from roles that don't exist anymore")
    @has_permission(Permission.PERMISSION)
    @app_commands.guild_only()
    async def cull(self, interaction: Interaction[commands.Bot]):
        assert interaction.guild is not None
        
        await interaction.response.defer(thinking=True)
        
        guild = await database.misc.get_by_id(interaction.guild.id)
        if guild is None:
            await interaction.followup.send(embed=error_embed("permissions aren't set up"))
            return
        
        count = 0
        for role_id in guild.permissions.keys():
            if interaction.guild.get_role(int(role_id)) is None:
                # race condition is fine
                # if two commands run at same time then both will end up removing all deleted roles anyways
                count += 1
                await database.misc.cull_permissions_from_role(interaction.guild.id, int(role_id))
        
        await interaction.followup.send(embed=success_embed(f"cleared permissions from {count} deleted role(s)"))

async def setup(bot: commands.Bot):
    await bot.add_cog(PermissionCog(bot))
