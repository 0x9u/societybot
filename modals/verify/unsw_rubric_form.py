from discord.ui import Modal, TextInput
from discord import Interaction


class UNSWRubricForm(Modal, title="Verification for UNSW (Rubric)"):
    """
    Collects membership ID and phone number to cross check against rubric memberships,
    whoever calls it must use await UNSWRubricForm.wait()
    """

    def __init__(self):
        super().__init__(timeout=600)

        self.membership_id = TextInput(label="Membership ID", required=True, max_length=50)
        self.phone_number = TextInput(label="Phone Number", placeholder="0412 345 678", required=True, max_length=20)

        self.submit_interaction: Interaction | None = None

        self.add_item(self.membership_id)
        self.add_item(self.phone_number)

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer(ephemeral=True, thinking=True)
        self.stop()
