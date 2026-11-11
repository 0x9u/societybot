from discord.ui import Modal, TextInput, View, Button, button
from discord import Interaction, ButtonStyle

from utils.embeds import error_embed
from utils.server.otp import verify_otp, otp_key, OTP_TIME

from database import database, VerifiedUser
from modals.verify.common import NOT_SET_UP, grant_verified


async def confirm_otp(interaction: Interaction, otp: str):
    assert interaction.guild is not None
    assert interaction.guild_id is not None
    await interaction.response.defer(ephemeral=True)

    guild_id = interaction.guild_id
    user_id = interaction.user.id

    server_config = await database.verify.get_settings(guild_id)
    if server_config is None:
        await interaction.followup.send(embed=error_embed(NOT_SET_UP), ephemeral=True)
        return

    otp_data = await database.verify.get_otp_by_id(guild_id, user_id)
    if otp_data is None:
        await interaction.followup.send(
            embed=error_embed("You don't have a code waiting, please run `/verify unsw_email` again."), ephemeral=True)
        return

    # one try per code, otherwise the 6 digits can be brute forced
    if not await database.verify.delete_otp_by_id(guild_id, user_id):
        await interaction.followup.send(embed=error_embed("That code was already used."), ephemeral=True)
        return

    if not verify_otp(otp_data.otp, otp_key(user_id, otp_data.email)) or otp_data.otp != otp:
        await interaction.followup.send(
            embed=error_embed("That code is wrong or expired, please run `/verify unsw_email` again."), ephemeral=True)
        return

    # the email was only free when the code was requested, two accounts can race for it
    if (await database.verify.get_verified_user_by_email(guild_id, otp_data.email)
            or await database.verify.get_verified_user_by_id(guild_id, user_id)):
        await interaction.followup.send(embed=error_embed("This email or account is already verified."), ephemeral=True)
        return

    await grant_verified(interaction, server_config, VerifiedUser(user_id=user_id, name=otp_data.name, email=otp_data.email),
                         "You have been verified.", "You're verified, but I couldn't give you the role. Please contact an admin.")


class OTPForm(Modal, title="Enter your verification code"):
    def __init__(self):
        super().__init__()
        self.code = TextInput(label="Code", placeholder="The 6 digit code from your email",
                              min_length=6, max_length=6)
        self.add_item(self.code)

    async def on_submit(self, interaction: Interaction):
        await confirm_otp(interaction, self.code.value.strip())


class EnterOTPView(View):
    def __init__(self):
        # a code stays valid for up to two windows, see verify_otp
        super().__init__(timeout=OTP_TIME * 2)

    @button(label="Click here to enter OTP", style=ButtonStyle.primary)
    async def enter(self, interaction: Interaction, _: Button):
        await interaction.response.send_modal(OTPForm())
