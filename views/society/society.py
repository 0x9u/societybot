from discord import Interaction, ButtonStyle
from discord.ui import View, Button, button

from utils.embeds import error_embed, fail_embed
from modals.society import TransactionForm, SupplierForm

class TransactionConfirmView(View):
    def __init__(self, user_id: int, transaction, *, timeout: float = 600, supplier: str | None = None):
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.transaction = transaction
        # claims only: when set, Confirm asks where it was bought, prefilled with this
        self.supplier = supplier
        self.confirmed = False
        self.cancelled = False

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                embed=error_embed("You do not have permission to interact with this transaction"),
                ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        # treat timeout as cancel, otherwise the caller re-prompts forever
        self.cancelled = True

    def _disable_all(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True

    @button(label="Confirm", style=ButtonStyle.green)
    async def confirm(self, interaction: Interaction, _: Button):
        if self.supplier is not None:
            form = SupplierForm(self.supplier)
            await interaction.response.send_modal(form)
            await form.wait()
            if form.submit_interaction is None:  # dismissed, they can press Confirm again
                return
            self.supplier = form.supplier.value.strip() or "Unknown"
            self.confirmed = True
            self._disable_all()
            await form.submit_interaction.edit_original_response(view=self)
            self.stop()
            return
        self.confirmed = True
        self._disable_all()
        await interaction.response.edit_message(view=self)
        self.stop()

    @button(label="Edit", style=ButtonStyle.blurple)
    async def edit(self, interaction: Interaction, _: Button):
        form = TransactionForm(transaction=self.transaction)
        await interaction.response.send_modal(form)
        await form.wait()
        if form.submit_interaction is None:  # dismissed, they can press Edit again
            return

        # the button interaction was used by the modal, reply and edit via the modal submit instead
        new_transaction = form.compile_transaction()
        if isinstance(new_transaction, str):
            await form.submit_interaction.followup.send(embed=error_embed(new_transaction), ephemeral=True)
            return

        self.transaction = new_transaction
        self._disable_all()
        await form.submit_interaction.edit_original_response(view=self)
        self.stop()


    @button(label="Cancel", style=ButtonStyle.red)
    async def cancel(self, interaction: Interaction, _: Button):
        self.cancelled = True
        self._disable_all()
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(embed=fail_embed("Receipts not added"), ephemeral=True)
        self.stop()
