from discord.ui import Modal, TextInput
from discord import Interaction

import asyncio


from utils.embeds import error_embed, success_embed
from utils.email import send_unsw_verify_email, UNSW_EMAIL_REGEX
from utils.server.otp import create_otp, otp_key
from modals.verify.otp_form import EnterOTPView

from database import database, VerifyOTPConfig

class UNSWForm(Modal, title="UNSW verification"):
    def __init__(self):
        super().__init__()

        self.email = TextInput(label="email", placeholder="your UNSW email", required=True, max_length=254)

        self.name = TextInput(label="name", placeholder="your name", required=True, max_length=100)

        self.add_item(self.email)
        self.add_item(self.name)

    async def on_submit(self, interaction: Interaction):
        # NOTE: assumes verification is already setup

        assert interaction.guild is not None
        assert interaction.guild_id is not None
        # NOTE: without thinking, a modal's defer ignores ephemeral and replies are public
        await interaction.response.defer(ephemeral=True, thinking=True)

        email_value = self.email.value.lower()
        name_value = self.name.value
        
        if not UNSW_EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("that's not a UNSW email")
                )
            return
        
        if await database.verify.get_verified_user_by_email(interaction.guild_id, email_value):
            await interaction.followup.send(
                embed=error_embed("that email's already used")
            )
            return
        
        otp = create_otp(otp_key(interaction.user.id, email_value))

        await database.verify.delete_otp_by_id(
            interaction.guild_id,
            interaction.user.id
        )

        await database.verify.insert_otp(
            interaction.guild_id,
            VerifyOTPConfig(
                user_id=interaction.user.id,
                email=email_value,
                name=name_value
            )
        ) 

        # smtplib is blocking, run it off the event loop
        if not await asyncio.to_thread(send_unsw_verify_email, otp, email_value, interaction.guild.name):
            await interaction.followup.send(
                embed=error_embed("couldn't send the email, try again later")
            )
            return

        await interaction.followup.send(
            embed=success_embed("code sent to your email, check spam if you can't see it"),
            view=EnterOTPView(),
            ephemeral=True
        )
        