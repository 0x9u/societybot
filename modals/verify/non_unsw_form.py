from discord.ui import Modal, TextInput
from discord import Interaction, Embed

from utils.embeds import error_embed, success_embed
from utils.email import EMAIL_REGEX

from database import database, VerifyNonOTPConfig
from modals.verify.common import NOT_SET_UP, post_approval

class NonUNSWForm(Modal, title="non-UNSW verification"):
    
    def __init__(self):
        super().__init__()
        self.name = TextInput(label="name", placeholder="your name", required=True, max_length=100)
        self.email = TextInput(label="email", placeholder="your email", required=True, max_length=254)
        
        self.add_item(self.name)
        self.add_item(self.email)
    
    async def on_submit(self, interaction: Interaction):
        assert interaction.guild_id is not None
        # NOTE: without thinking, a modal's defer ignores ephemeral and replies are public
        await interaction.response.defer(ephemeral=True, thinking=True)

        email_value = self.email.value.lower()
        name_value = self.name.value
        
        if not EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("that's not an email")
                )
            return
        
        verify_config = await database.verify.get_settings(interaction.guild_id)
        if verify_config is None:
            await interaction.followup.send(embed=error_embed(NOT_SET_UP))
            return

        # check before inserting, otherwise the request gets saved anyway
        if await database.verify.get_verified_user_by_email(interaction.guild_id, email_value):
            await interaction.followup.send(
                embed=error_embed("that email's already used")
            )
            return

        await database.verify.insert_non_otp(
            interaction.guild_id,
            VerifyNonOTPConfig(
                user_id=interaction.user.id,
                name=name_value,
                email=email_value
            )
        )


        embed = Embed(title=f"{interaction.user.name} wants to verify",
            description=f"accept: `/verify nonunsw_accept <@{interaction.user.id}>`"
            f"\ndecline: `/verify nonunsw_decline <@{interaction.user.id}>`"
        )
        embed.add_field(name="full name:", value=name_value)
        embed.add_field(name="email:", value=email_value)

        if not await post_approval(interaction.client, verify_config, embed):
            # nobody would ever see the request, dont leave them stuck w/ it
            await database.verify.delete_non_otp_by_id(interaction.guild_id, interaction.user.id)
            await interaction.followup.send(
                embed=error_embed("can't post in the approval channel, tell an admin")
            )
            return
        
        await interaction.followup.send(
            embed=success_embed("sent, an admin needs to approve it")
        )
        
        