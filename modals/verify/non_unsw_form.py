from discord.ui import Modal, TextInput
from discord import Interaction, Embed

from utils.embeds import error_embed, success_embed
from utils.email import EMAIL_REGEX

from database import database, VerifyNonOTPConfig
from modals.verify.common import NOT_SET_UP, post_approval

class NonUNSWForm(Modal, title="Non-UNSW verification"):
    
    def __init__(self):
        super().__init__()
        self.name = TextInput(label="Name", placeholder="Your name", required=True, max_length=100)
        self.email = TextInput(label="Email", placeholder="Your email", required=True, max_length=254)
        
        self.add_item(self.name)
        self.add_item(self.email)
    
    async def on_submit(self, interaction: Interaction):
        assert interaction.guild_id is not None
        # without thinking, a modal's defer ignores ephemeral and the replies are public
        await interaction.response.defer(ephemeral=True, thinking=True)

        email_value = self.email.value.lower()
        name_value = self.name.value
        
        if not EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("Invalid email")
                )
            return
        
        verify_config = await database.verify.get_settings(interaction.guild_id)
        if verify_config is None:
            await interaction.followup.send(embed=error_embed(NOT_SET_UP))
            return

        # check before inserting, otherwise the request is saved anyway
        if await database.verify.get_verified_user_by_email(interaction.guild_id, email_value):
            await interaction.followup.send(
                embed=error_embed("This email is already in use!")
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


        embed = Embed(title=f"{interaction.user.name} -> VERIFY REQUEST",
            description=f"To verify them, do `/verify nonunsw_accept <@{interaction.user.id}>`"
            f"\nOr to decline them, do `/verify nonunsw_decline <@{interaction.user.id}>`"
        )
        embed.add_field(name="Full Name:", value=name_value)
        embed.add_field(name="Email:", value=email_value)

        if not await post_approval(interaction.client, verify_config, embed):
            # nobody would ever see the request, don't leave them stuck with it
            await database.verify.delete_non_otp_by_id(interaction.guild_id, interaction.user.id)
            await interaction.followup.send(
                embed=error_embed("I can't post in the approval channel (please contact an admin!)")
            )
            return
        
        await interaction.followup.send(
            embed=success_embed("Sent! You will have to wait for an admin to approve your request.")
        )
        
        