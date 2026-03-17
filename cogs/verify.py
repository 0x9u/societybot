from discord.ext import commands
from discord import app_commands, Interaction, Role, TextChannel, NotFound

import logging

from database import database, VerifyConfig, VerifiedUser
from utils.embeds import error_embed, success_embed
from utils.otp import verify_otp

from modals.verify import nonUNSWForm, UNSWForm

from views.pagination import PageData, PaginationView, Page

class Verify(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    
    verify_group = app_commands.Group(name="verify", description="verification commands")

    @verify_group.command(name="setup", description="Setup verification for this server")
    @app_commands.describe(
        verified_role="Role to be given once a user becomes verified.",
        approval_channel="Channel for non UNSW verification requests to be sent to."
    )

    async def setup(self, interaction: Interaction, verified_role : Role, approval_channel: TextChannel):
        await interaction.response.defer()

        guild_id = interaction.guild_id
        verified_role_id = verified_role.id
        approval_channel_id = approval_channel.id

        await database.verify.update_by_id(
            guild_id,
            VerifyConfig(_id=guild_id,
                         verify_role_id=verified_role_id,
                         approval_channel_id=approval_channel_id
            ), upsert=True
        )

        await interaction.followup.send(embed=success_embed("Setup completed for verify."))
            
    @verify_group.command(name="unsw", description="Verify your UNSW account for this server")
    async def unsw(self, interaction : Interaction):
        server_config = await database.verify.get_by_id(interaction.guild_id)
        if server_config is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return

        verified = await database.verify.get_verified_user_by_id(interaction.user.id)
        if verified is not None:
            await interaction.response.send_message(
                embed=error_embed("You are already verified on this server!")
            )
            return

        await interaction.response.send_modal(UNSWForm())
    
    @verify_group.command(name="confirm", description="Confirm your OTP (UNSW)")
    @app_commands.describe(otp="OTP code given to you via email.")
    async def confirm(self, interaction: Interaction, otp: str):
        await interaction.response.defer()

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        server_config = await database.verify.get_by_id()
        if server_config is None:
            await interaction.followup.send(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return

        otp = await database.verify.get_otp_by_id(guild_id, user_id)
        if otp is None:
            await interaction.followup.send(
                embed=error_embed("You don't have an associated OTP, please run `/verify unsw` first")
            )
            return

        if not verify_otp(otp.otp) or otp.otp != otp:
            await interaction.followup.send(
                embed=error_embed("OTP is invalid, please run `/verify unsw` again.")
            )
            # existing otp should be overwritten when user runs /verify unsw
            return
        
        await database.verify.delete_otp_by_id(guild_id, user_id)
        
        await database.verify.insert_verified_user(guild_id,
                VerifiedUser(user_id=user_id, name=otp.name,
                             email=otp.email))

        try:
            role = await interaction.guild.fetch_role(server_config.verify_role_id)
        except NotFound:
            await interaction.followup.send(embed=error_embed(
                "You have been verified; however, the verified role doesn't exist, or this bot doesn't have sufficient permissions. (CONTACT AN ADMIN)"
            ))
            return
        
        await interaction.user.add_roles(role)
        
        await interaction.followup.send(embed=success_embed(
            "You have been verified."
        ))

    @verify_group.command(name="nonunsw", description="Verify your account if you are not from UNSW")
    async def nonunsw(self, interaction: Interaction):
        server_config = await database.verify.get_by_id(interaction.guild_id)
        if server_config is None:
            await interaction.response.send_message(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return
        
        verified = await database.verify.get_verified_user_by_id(interaction.user.id)
        if verified is not None:
            await interaction.response.send_message(
                embed=error_embed("You are already verified on this server!")
            )
            return

        await interaction.response.send_modal(nonUNSWForm())
    
    @verify_group.command(name="nonunsw_accept", description="(MUST HAVE BAN PERMISSION), Accept non unsw member into server.")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(user_id="Id of user")
    async def nonunsw_accept(self, interaction: Interaction, user_id : int):
        await interaction.response.defer()

        guild_id = interaction.guild_id

        server_config = await database.verify.get_by_id(guild_id)
        if server_config is None:
            await interaction.followup.send(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return


        non_otp = await database.verify.get_non_otp_by_id(guild_id, user_id)

        if non_otp is None:
            await interaction.followup.send(
                embed=error_embed("User doesn't have associated OTP")
            )
            return
        await database.verify.delete_non_otp_by_id(guild_id, user_id)
        
        await database.verify.insert_verified_user(guild_id,
                VerifiedUser(user_id=user_id, name=non_otp.name,
                             email=non_otp.email))
        try:
            role = await interaction.guild.fetch_role(server_config.verify_role_id)
        except NotFound:
            await interaction.followup.send(embed=error_embed(
                "User verified; however, the verified role doesn't exist, or this bot doesn't have sufficient permissions."
            ))
        
        try:
            member = await interaction.guild.fetch_member(user_id)
            member.add_roles(role)
        except NotFound:
            await interaction.followup.send(embed=success_embed(
                "User verified; however, they have left the server :("
            ))
    
    @verify_group.command(name="nonunsw_decline", description="(MUST HAVE BAN PERMISSION), Decline non unsw member into server.")
    @app_commands.describe(user_id="Id of user")
    @app_commands.checks.has_permissions(ban_members=True)
    async def nonunsw_decline(self, interaction: Interaction, user_id : int):
        await interaction.response.defer()

        guild_id = interaction.guild_id

        server_config = await database.verify.get_by_id(guild_id)
        if server_config is None:
            await interaction.followup.send(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return
        
        deleted = await database.verify.delete_non_otp_by_id(guild_id, user_id)
        if not deleted:
            await interaction.followup.send(
                embed=error_embed("User doesn't have an associated verification request.")
            )
            return
        
        try:
            member = await interaction.guild.fetch_member(user_id)
            await member.send(f"Your verification request for {interaction.guild.name} has been declined.")
        except NotFound:
            logging.warning("Couldn't DM user about declined verification request.")

    @verify_group.command(name="nonunsw_list", description="(MUST HAVE BAN PERMISSION), List all verification requests for unsw members.")
    @app_commands.checks.has_permissions(ban_members=True)
    async def nonunsw_list(self, interaction: Interaction):
        await interaction.response.defer()

        server_config = await database.verify.get_by_id(interaction.guild_id)
        if server_config is None:
            await interaction.followup.send(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return
        
        pages: PageData = []

        for non_otp in server_config.non_otp:
            has_left = False
            try:
                member = await interaction.guild.fetch_member(non_otp.user_id)
            except NotFound:
                has_left = True
                
            pages.append(
                Page(
                    f"{non_otp.name}",
                    f"Discord: {member.name if not has_left else '(LEFT) ' + non_otp.user_id}\nEmail: {non_otp.email}"
                )
            )

        view = await PaginationView.create(
            interaction, pages, title="Verification Requests", description="Verification Requests for NON-UNSW users")
        await view.wait()

    @verify_group.command(name="nonunsw_cancel" , description="Cancel verification request for non unsw members.")
    async def nonunsw_cancel(self, interaction: Interaction):
        await interaction.response.defer()

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        server_config = await database.verify.get_by_id()
        if server_config is None:
            await interaction.followup.send(
                embed=error_embed("Please setup verification first (run `/verify setup`)"))
            return

        deleted = await database.verify.delete_non_otp_by_id(guild_id, user_id)
        if not deleted:
            await interaction.followup.send(
                embed=error_embed("You don't have an associated verification request.")
            )
        else:
            await interaction.followup.send(
                embed=success_embed("Successfully cancelled verification request.")
            )
        
        

async def setup(bot : commands.Bot):
    bot.add_cog(Verify(bot))