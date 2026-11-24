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
            embed=error_embed("you don't have a code waiting, run `/verify unsw_email` again"), ephemeral=True)
        return

    # one try per code, otherwise the 6 digits can be brute forced
    if not await database.verify.delete_otp_by_id(guild_id, user_id):
        await interaction.followup.send(embed=error_embed("that code was already used"), ephemeral=True)
        return

    if not verify_otp(otp, otp_key(user_id, otp_data.email)):
        await interaction.followup.send(
            embed=error_embed("wrong or expired code, run `/verify unsw_email` again"), ephemeral=True)
        return

    # email was only free when the code was requested, two accounts can race for it
    if (await database.verify.get_verified_user_by_email(guild_id, otp_data.email)
            or await database.verify.get_verified_user_by_id(guild_id, user_id)):
        await interaction.followup.send(embed=error_embed("that email or account is already verified"), ephemeral=True)
        return

    await grant_verified(interaction, server_config, VerifiedUser(user_id=user_id, name=otp_data.name, email=otp_data.email),
                         "you are verified", "you are verified, but i couldn't give you the role, ask an admin")


class OTPForm(Modal, title="enter your verification code"):
    def __init__(self):
        super().__init__()
        self.code = TextInput(label="code", placeholder="the 6 digit code from your email",
                              min_length=6, max_length=6)
        self.add_item(self.code)

    async def on_submit(self, interaction: Interaction):
        await confirm_otp(interaction, self.code.value.strip())


class EnterOTPView(View):
    def __init__(self):
        # code stays valid for up to two windows, see verify_otp
        super().__init__(timeout=OTP_TIME * 2)

    @button(label="enter code", style=ButtonStyle.primary)
    async def enter(self, interaction: Interaction, _: Button):
        await interaction.response.send_modal(OTPForm())
