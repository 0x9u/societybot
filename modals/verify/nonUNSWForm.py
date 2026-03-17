from typing import cast

from discord.ui import Modal, Label, TextInput
from discord import Interaction, Embed

import re

from utils.embeds import error_embed, success_embed

from database import database, VerifyNonOTPConfig

EMAIL_REGEX = re.compile("[^@]+@[^@]+\.[^@]+")

class NonUNSWForm(Modal, title="Verification for NON UNSW"):
    
    name = Label(text="Full Name", component=TextInput())
    email = Label(text="Email", component=TextInput())

    async def on_submit(self, interaction: Interaction):
        await interaction.response.defer()

        name_component = cast(TextInput, self.name.component)
        email_component = cast(TextInput, self.email.component)

        existing_non_otp = await database.verify.get_non_otp_by_id(
            interaction.guild_id,
            interaction.user.id
        )

        if existing_non_otp is not None:
            await interaction.followup.send(
                embed=error_embed("You already signed up as a non UNSW user (Please run `/verify nonunsw_cancel` to cancel it!)")
            )
            return

        email_value = email_component.value
        name_value = name_component.value
        
        if not EMAIL_REGEX.match(email_value):
            await interaction.followup.send(
                embed=error_embed("Invalid email")
                )
            return
        
        verify_config = await database.verify.get_by_id(interaction.guild_id)
        channel = await interaction.client.fetch_channel(verify_config.approval_channel_id)
        if channel is None:
            await interaction.followup.send(
                embed=error_embed("Approval channel doesn't exist (please contact an admin!)")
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
            description=f"To verify them, do `/verify nonunsw_accept {interaction.user.id}`"
        )
        embed.add_field(name="Full Name:", value=name_value)
        embed.add_field(email="Email:", value=email_value)

        await channel.send(embed=embed)
        
        await interaction.followup.send(
            embed=success_embed("Sent! You will have to wait for an admin to approve your request.")
        )
        
        