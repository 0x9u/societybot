from discord import Client, Embed, HTTPException, Interaction, Member
from discord.abc import Messageable

from database import database, VerifyConfig, VerifiedUser
from utils.embeds import error_embed, success_embed

NOT_SET_UP = "Verification isn't set up. Run `/verify setup` first."


async def post_approval(client: Client, server_config: VerifyConfig, embed: Embed) -> bool:
    """Posts embed in the approval channel, False if it's missing or I can't post there"""
    try:
        channel = await client.fetch_channel(server_config.approval_channel_id)
        if not isinstance(channel, Messageable):
            return False
        await channel.send(embed=embed)
    except HTTPException:  # includes NotFound and Forbidden
        return False
    return True


async def grant_verified(interaction: Interaction, server_config: VerifyConfig, user: VerifiedUser,
                         done: str, no_role: str) -> Member | None:
    """Saves user as verified, gives them the role and replies done (or no_role), assumes interaction is deferred"""
    assert interaction.guild is not None
    await database.verify.insert_verified_user(interaction.guild.id, user)
    try:
        role = await interaction.guild.fetch_role(server_config.verify_role_id)
        member = await interaction.guild.fetch_member(user.user_id)
        await member.add_roles(role)
    except HTTPException:  # includes NotFound and Forbidden, they're saved either way
        await interaction.followup.send(embed=error_embed(no_role), ephemeral=True)
        return None
    await interaction.followup.send(embed=success_embed(done), ephemeral=True)
    return member
