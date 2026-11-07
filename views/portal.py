from discord import Interaction, ButtonStyle
from discord.ui import View, Button, button

from utils.embeds import error_embed


class ConfirmView(View):
    def __init__(self, user_id: int, confirm_label: str = "I agree, submit", *, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.user_id = user_id
        self.confirmed = False
        self.confirm.label = confirm_label

    async def interaction_check(self, interaction: Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(embed=error_embed("This isn't yours."), ephemeral=True)
            return False
        return True

    async def _finish(self, interaction: Interaction, confirmed: bool):
        self.confirmed = confirmed
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    @button(label="Confirm", style=ButtonStyle.green)
    async def confirm(self, interaction: Interaction, _: Button):
        await self._finish(interaction, True)

    @button(label="Cancel", style=ButtonStyle.red)
    async def cancel(self, interaction: Interaction, _: Button):
        await self._finish(interaction, False)
