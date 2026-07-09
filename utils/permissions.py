from discord.ext import commands
from discord import app_commands, Interaction, Member

from database import Permission, database, PermissionConfig

class PermissionError(app_commands.CheckFailure):
    pass

# TODO: support multiple permissions (allow multiple permissions to use command)
def has_permission(permission: Permission):
    async def predicate(interaction: Interaction[commands.Bot]) -> bool:
        if interaction.guild is None:
            raise PermissionError("This command can only be used in a server.")
            
        guild = await database.permissions.get_by_id(interaction.guild.id) or PermissionConfig(id=interaction.guild.id)
        roles = interaction.user.roles
        
        is_owner = await interaction.client.is_owner(interaction.user)
        
        if isinstance(interaction.user, Member) and interaction.user.guild_permissions.administrator \
            or is_owner:
            return True
        
        for role in roles:
            if permission in guild.permissions.get(str(role.id), []):
                return True
        
        raise PermissionError(f"You need to have a role that has the {permission.name} permission to use this command.")
         
    return app_commands.check(predicate)
