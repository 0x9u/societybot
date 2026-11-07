from discord.ui import Modal, TextInput
from discord import Interaction

from typing import cast

import asyncio


from utils.embeds import error_embed, success_embed
from utils.email import send_unsw_verify_email, UNSW_EMAIL_REGEX
from utils.server.otp import create_otp, otp_key
from modals.verify.otp_form import EnterOTPView

from database import database, VerifyOTPConfig

class UNSWForm(Modal, title="Verification for UNSW"):
    def __init__(self):
        super().__init__()

        self.email = TextInput(label="Email", placeholder="Your UNSW email", required=True)

        self.name = TextInput(label="Name", placeholder="Your name", required=True)

        self.add_item(self.email)
        self.add_item(self.name)

    async def on_submit(self, interaction: Interaction):
        # NOTE: assumes verification is already setup

        assert interaction.guild is not None
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        email_component = cast(TextInput, self.email)
        name_component = cast(TextInput, self.name)

        email_value = email_component.value.lower()
        name_value = name_component.value
        
        if not UNSW_EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("Invalid UNSW email")
                )
            return
        
        if await database.verify.get_verified_user_by_email(interaction.guild_id, email_value):
            await interaction.followup.send(
                embed=error_embed("This email is already in use!")
            )
            return
        
        otp = create_otp(otp_key(interaction.user.id, email_value))

        # delete existing otp if there exists one
        await database.verify.delete_otp_by_id(
            interaction.guild_id,
            interaction.user.id
        )

        await database.verify.insert_otp(
            interaction.guild_id,
            VerifyOTPConfig(
                user_id=interaction.user.id,
                otp=otp,
                email=email_value,
                name=name_value
            )
        ) 

        # smtplib is blocking, run it off the event loop
        if not await asyncio.to_thread(send_unsw_verify_email, otp, email_value, interaction.guild.name):
            await interaction.followup.send(
                embed=error_embed("Failed to send verification email, please try again later.")
            )
            return

        await interaction.followup.send(
            embed=success_embed("Sent a code to your email! If it's not in your inbox, check your spam.\n"
                                "Lost this message? Run `/verify unsw_email` again for a new code."),
            view=EnterOTPView(),
            ephemeral=True
        )
        