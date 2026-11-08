from functools import partial
from discord.ext import commands
from utils.categories import SOCIETY
from discord import app_commands, Interaction

from database import database, BankAccount
from database.portal import BOOKING_CONTACT_FIELDS, CLOSED_ROOM_STATUSES
from utils.embeds import success_embed
from cogs.society.claims import ACCOUNT_REGEX
from cogs.society.claims import BSB_REGEX
from modals.society import bank_form, details_form
from utils.society.portal import clean_zid, valid_phone


class Member(commands.GroupCog, name="member", description="Your own details, saved for claims and room bookings",
             group_extras={"category": SOCIETY}):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="set_details", description="Save the name, zID and phone that fill in your room bookings.")
    async def set_details(self, interaction: Interaction):
        current = await database.bank_accounts.get_by_id(interaction.user.id)
        form = details_form("Your details", current and current.full_name, current and current.zid, current and current.phone,
                            (current and current.position) or "Member", position_required=False)
        await form.send(interaction, retry=partial(self.set_details.callback, self))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        full_name, phone, position = form["full_name"], form["phone"], form["position"] or "Member"
        zid = clean_zid(form["zid"])
        if zid is None:
            await form.fail("zID must be 7 digits, e.g. z1234567.")
            return
        if not valid_phone(phone):
            await form.fail("Phone must be a phone number, e.g. 0400 000 000.")
            return
        saved = await database.bank_accounts.get_by_id(interaction.user.id) or BankAccount(_id=interaction.user.id)
        details = saved.model_copy(update={"full_name": full_name.strip(), "zid": zid,
                                           "phone": phone.strip(), "position": position.strip()})
        await database.bank_accounts.update_by_id(interaction.user.id, details, upsert=True)
        await interaction.followup.send(embed=success_embed(f"Saved. Your room bookings will list {details.full_name}."))

    @app_commands.command(name="set_bank", description="Save the bank account your reimbursements are paid to.")
    async def bank_details(self, interaction: Interaction):
        current = await database.bank_accounts.get_by_id(interaction.user.id)
        form = bank_form(current and current.account_name, current and current.bsb, current and current.account_number,
                         current and current.pay_id)
        await form.send(interaction, retry=partial(self.bank_details.callback, self))
        await form.wait()
        if form.submit_interaction is None:
            return
        interaction = form.submit_interaction
        account_name, pay_id = form["account_name"], form.optional("pay_id")
        bsb, account_number = form["bsb"], form["account_number"].replace(" ", "")
        if not BSB_REGEX.match(bsb) or not ACCOUNT_REGEX.match(account_number):
            await form.fail("BSB must be 6 digits and the account number 4-10 digits.")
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
        await database.room_bookings.clear_fields(interaction.user.id, CLOSED_ROOM_STATUSES, BOOKING_CONTACT_FIELDS)
        await interaction.followup.send(embed=success_embed(
            "Details deleted. Save your bank account again before any open claim can be paid."))


async def setup(bot: commands.Bot):
    await bot.add_cog(Member(bot))
