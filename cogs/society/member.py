import re

from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction

from database import database, BankAccount
from utils.embeds import error_embed, success_embed
from cogs.society.claims import ACCOUNT_REGEX
from cogs.society.claims import BSB_REGEX


class Member(commands.GroupCog, name="member", description="Your own details, saved for claims and room bookings",
             group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="set_details", description="Save the name, zID and phone that fill in your room bookings.")
    @app_commands.describe(full_name="Your name as on your student ID", zid="Your zID, e.g. z1234567",
                           phone="Your phone number", position="Your position in the club")
    async def set_details(self, interaction: Interaction, full_name: app_commands.Range[str, 1, 100], zid: str,
                          phone: app_commands.Range[str, 6, 20], position: app_commands.Range[str, 1, 100] = "Member"):
        await interaction.response.defer(ephemeral=True)
        zid = zid.strip().lower()
        if not re.fullmatch(r"z?\d{7}", zid):
            await interaction.followup.send(embed=error_embed("zID must be 7 digits, e.g. z1234567."))
            return
        saved = await database.bank_accounts.get_by_id(interaction.user.id) or BankAccount(_id=interaction.user.id)
        details = saved.model_copy(update={"account_name": full_name.strip(), "zid": "z" + zid.lstrip("z"),
                                           "phone": phone.strip(), "position": position.strip()})
        await database.bank_accounts.update_by_id(interaction.user.id, details, upsert=True)
        await interaction.followup.send(embed=success_embed(f"Saved. Your room bookings will list {details.full_name}."))

    @app_commands.command(name="set_bank", description="Save the bank account your reimbursements are paid to.")
    @app_commands.describe(bsb="6 digits, e.g. 123-456", account_number="4-10 digits")
    async def bank_details(self, interaction: Interaction, account_name: app_commands.Range[str, 1, 100],
                           bsb: str, account_number: str, pay_id: app_commands.Range[str, 1, 100] | None = None):
        await interaction.response.defer(ephemeral=True)
        bsb, account_number = bsb.strip(), account_number.strip().replace(" ", "")
        if not BSB_REGEX.match(bsb) or not ACCOUNT_REGEX.match(account_number):
            await interaction.followup.send(embed=error_embed("BSB must be 6 digits and the account number 4-10 digits."))
            return
        digits = bsb.replace("-", "")
        saved = await database.bank_accounts.get_by_id(interaction.user.id) or BankAccount(_id=interaction.user.id)
        bank = saved.model_copy(update={"account_name": account_name.strip(), "bsb": f"{digits[:3]}-{digits[3:]}",
                                        "account_number": account_number, "pay_id": pay_id})
        await database.bank_accounts.update_by_id(interaction.user.id, bank, upsert=True)
        await interaction.followup.send(embed=success_embed(
            f"Saved. Reimbursements go to the account ending in {account_number[-3:]}."))

    @app_commands.command(name="clear_details", description="Delete your saved details and bank account.")
    async def clear_bank_details(self, interaction: Interaction):
        await interaction.response.defer(ephemeral=True)
        await database.bank_accounts.delete_by_id(interaction.user.id)
        await interaction.followup.send(embed=success_embed(
            "Details deleted. Save your bank account again before any open claim can be paid."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Member(bot))
