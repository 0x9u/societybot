from discord.ui import Modal, TextInput, Label
from discord import Interaction

from typing import cast

# entered when the rubric account has no phone number
NO_PHONE_NUMBER = "n/a"

class UNSWZidForm(Modal, title="Verification for UNSW (Rubric)"):
    """
    Collects zID and phone number to cross check against rubric memberships,
    whoever calls it must use await UNSWZidForm.wait()
    """

    def __init__(self):
        super().__init__(timeout=600)

        self.zid = TextInput(label="zID", placeholder="z1234567", required=True,
                             min_length=8, max_length=8)

        self.phone_number = Label(
            text="Phone Number",
            description="Phone number on your rubric membership, enter N/A if you don't have one associated",
            component=TextInput(placeholder="0412 345 678 or N/A", required=True, max_length=20)
        )

        self.submit_interaction: Interaction | None = None

        self.add_item(self.zid)
        self.add_item(self.phone_number)

    @property
    def phone_number_value(self) -> str:
        return cast(TextInput, self.phone_number.component).value

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer(ephemeral=True, thinking=True)
        self.stop()
