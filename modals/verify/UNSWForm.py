from discord.ui import Modal, Label, TextInput
from discord import Interaction

from typing import cast

import re

from utils.embeds import error_embed, success_embed
from utils.email import send_unsw_verify_email
from utils.otp import create_otp

from database import database, VerifyOTPConfig

EMAIL_REGEX = re.compile(
    "^(z[0-9]{7}@ad\.unsw\.edu\.au|"
    "([a-zA-Z_]+\.[a-zA-Z_]+|[a-zA-Z_]+)"
    "@(student\.)?unsw\.edu\.au)$")

class UNSWForm(Modal, title="Verification for UNSW"):
    name = Label(text="Full Name", component=TextInput())
    email = Label(text="UNSW Email", component=TextInput())

    async def on_submit(self, interaction: Interaction):
        # NOTE: assumes verification is already setup

        await interaction.response.defer()

        existing_non_otp = await database.verify.get_non_otp_by_id(
            interaction.guild_id,
            interaction.user.id
        )

        if existing_non_otp is not None:
            await interaction.followup.send(
                embed=error_embed("You already signed up as a non UNSW user (Please run `/verify nonunsw_cancel` to cancel it!)")
            )
            return

        email_component = cast(TextInput, self.email.component)
        name_component = cast(TextInput, self.name.component)

        email_value = email_component.value
        name_value = name_component.value
        
        if not EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("Invalid UNSW email")
                )
            return
        
        otp = create_otp()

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

        send_unsw_verify_email(otp, email_value, interaction.guild.name)

        await interaction.followup.send(
            embed=success_embed("Sent verification email!")
        )
        