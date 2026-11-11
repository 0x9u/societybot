from typing import Any

from discord.ext import commands
from discord import app_commands, Interaction, Member

from database import Permission, database, MiscConfig

class PermissionError(app_commands.CheckFailure):
    pass

async def user_has_permission(interaction: Interaction[Any], permission: Permission) -> bool:
    return await user_has_any_permission(interaction, (permission,))

async def user_has_any_permission(interaction: Interaction[Any], permissions: tuple[Permission, ...]) -> bool:
    if interaction.guild is None or not isinstance(interaction.user, Member):
        return False

    if interaction.user.guild_permissions.administrator or await interaction.client.is_owner(interaction.user):
        return True

    guild = await database.misc.get_by_id(interaction.guild.id) or MiscConfig(_id=interaction.guild.id)
    return any(p in guild.permissions.get(str(role.id), []) for role in interaction.user.roles for p in permissions)

# TODO: support multiple permissions (allow multiple permissions to use command)
def has_permission(permission: Permission):
    async def predicate(interaction: Interaction[commands.Bot]) -> bool:
        if interaction.guild is None or not isinstance(interaction.user, Member):
            raise PermissionError("This command can only be used in a server.")

        if await user_has_permission(interaction, permission):
            return True

        raise PermissionError(f"You need to have a role that has the {permission.name} permission to use this command.")

    predicate.permission = permission  # type: ignore[attr-defined]  # /help lists it
         
    return app_commands.check(predicate)

def can_end_game(interaction: Interaction, host_id: int) -> bool:
    # the host, or anyone who can manage the server, can stop a channel's game
    return interaction.user.id == host_id or (
        isinstance(interaction.user, Member) and interaction.user.guild_permissions.manage_guild)
