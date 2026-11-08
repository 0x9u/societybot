import asyncio
from decimal import Decimal, InvalidOperation

from discord import ButtonStyle, HTTPException, Interaction, SelectOption, TextStyle
from discord.ui import Button, Label, Modal, Select, TextInput, View, button


def parse_amount(value: str) -> Decimal | None:
    try:
        amount = Decimal(value.strip().lstrip("$").replace(",", ""))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


class _Step(Modal):
    def __init__(self, flow: "MultiStepModal", index: int):
        super().__init__(title=f"{flow.title} ({index + 1}/{len(flow.steps)})"[:45], timeout=MultiStepModal.TIMEOUT)
        self.flow, self.index = flow, index
        for field in flow.steps[index]:
            self.add_item(field)

    async def on_submit(self, interaction: Interaction):
        await self.flow._submitted(interaction, self.index)

    async def on_timeout(self):
        # later steps can be reopened from the button, so its timeout ends those
        if self.index == 0:
            self.flow._done.set()


class _Continue(View):
    def __init__(self, flow: "MultiStepModal", index: int):
        super().__init__(timeout=MultiStepModal.TIMEOUT)
        self.flow, self.index = flow, index

    @button(label="Continue", style=ButtonStyle.primary)
    async def next_step(self, interaction: Interaction, _: Button):
        await interaction.response.send_modal(_Step(self.flow, self.index))

    async def on_timeout(self):
        self.flow._done.set()


class MultiStepModal:
    """Asks for more fields than one modal holds (5). Discord can't open a modal from a modal, so a Continue button
    sits between steps. `await send(interaction)`, then `await wait()`; `submit_interaction` is deferred and ephemeral,
    or None if they gave up."""
    TIMEOUT = 900  # a description takes a while to write

    def __init__(self, title: str, steps: list[list[TextInput | Label]]):
        self.title, self.steps = title, steps
        self.submit_interaction: Interaction | None = None
        self._done = asyncio.Event()
        self._prompt: tuple[Interaction, View] | None = None
        self._origin: Interaction | None = None

    async def send(self, interaction: Interaction) -> None:
        self._origin = interaction
        await interaction.response.send_modal(_Step(self, 0))

    async def wait(self) -> None:
        await self._done.wait()

    def __getitem__(self, key: str) -> str:
        inputs = (f.component if isinstance(f, Label) else f for step in self.steps for f in step)
        found = next(i for i in inputs if i.custom_id == key)
        if isinstance(found, Select):
            return found.values[0] if found.values else ""
        return found.value.strip()

    def optional(self, key: str) -> str | None:
        return self[key] or None

    async def _submitted(self, interaction: Interaction, index: int) -> None:
        if self._prompt:
            prompt, view = self._prompt
            view.stop()
            try:
                await prompt.delete_original_response()
            except HTTPException:
                pass  # only the leftover button, the answers are safe
            self._prompt = None
        if index + 1 < len(self.steps):
            view = _Continue(self, index + 1)
            self._prompt = (interaction, view)
            await interaction.response.send_message(f"Step {index + 1} of {len(self.steps)} saved.", view=view, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        self.submit_interaction = interaction
        if self._origin:  # so the global error handler can clear the spinner
            self._origin.extras["submit_interaction"] = interaction
        self._done.set()


class EventForm(MultiStepModal):
    def __init__(self):
        self.name = TextInput(label="Event name", max_length=200)
        self.description = TextInput(label="Description", style=TextStyle.paragraph, max_length=4000)
        self.start_at = TextInput(label="Start (YYYY-MM-DD HH:MM)", max_length=16)
        self.end_at = TextInput(label="End (YYYY-MM-DD HH:MM)", max_length=16)
        self.expenditure = TextInput(label="Anticipated expenditure ($)", default="0", max_length=12)
        self.income = TextInput(label="Anticipated income ($)", default="0", max_length=12)
        super().__init__("Publish event", [[self.name, self.description, self.start_at, self.end_at],
                                           [self.expenditure, self.income]])


def field(key: str, label: str, max_length: int, *, min_length: int | None = None, required: bool = True,
          default: str | None = None, long: bool = False) -> TextInput:
    return TextInput(custom_id=key, label=label, max_length=max_length, min_length=min_length, required=required,
                     default=default[:max_length] if default else None,  # a modal with an over-long default won't open
                     style=TextStyle.paragraph if long else TextStyle.short)


def choice(key: str, label: str, options: list[tuple[str, str]], *, required: bool = True, default: str | None = None) -> Label:
    return Label(text=label, component=Select(
        custom_id=key, required=required, min_values=1 if required else 0, max_values=1,
        options=[SelectOption(label=name, value=value, default=value == default) for name, value in options]))


WHEN = "(YYYY-MM-DD HH:MM)"


def content_form() -> MultiStepModal:
    return MultiStepModal("Content request", [
        [field("event_name", "Event name", 200), field("start", f"Event start {WHEN}", 16),
         field("end", f"Event end {WHEN}", 16, required=False),
         field("deadline", f"Content needed by {WHEN}", 16)],
        [field("key_points", "What should the post say?", 2000, long=True),
         field("notes", "Other notes", 1000, required=False, long=True)]])


def room_form(event_types: list[str], locations: list[tuple[str, str]], campuses: list[str]) -> MultiStepModal:
    return MultiStepModal("Room booking", [
        [field("event_name", "Event name", 200), choice("event_type", "Event type", [(t, t) for t in event_types]),
         field("date", "Date (YYYY-MM-DD)", 20), field("start_time", "Start time, 24h (HH:MM)", 20),
         field("end_time", "End time, 24h (HH:MM)", 20)],
        [field("description", "Description", 2000, long=True), field("max_attendees", "Maximum attendees", 6),
         choice("location", "Preferred location", locations),
         choice("campus", "Preferred part of campus", [(c, c) for c in campuses], required=False),
         field("room_requirements", "Room requirements", 1000, long=True)],
        [field("external_guests", "External guests, who are they?", 500, required=False, long=True),
         field("external_guest_count", "How many external guests?", 6, required=False),
         choice("loud_music", "Will there be loud music?", [("No", "No"), ("Yes", "Yes")], default="No"),
         field("sponsorship", "Sponsorship details", 500, required=False, long=True),
         field("ticketing", "Ticketing details", 500, required=False, long=True)],
        [field("other_clubs", "Other clubs running this with you", 300, required=False),
         field("flexible_dates", "Other dates and times that would work", 300, required=False),
         field("repeating", "Details if this repeats", 500, required=False, long=True)],
        [field("safety_officer_name", "Safety officer name, if not you", 100, required=False),
         field("safety_officer_zid", "Safety officer zID", 8, min_length=7, required=False),
         field("safety_officer_phone", "Safety officer phone", 20, min_length=6, required=False)]])


def details_form(title: str, name: str | None, zid: str | None, phone: str | None, position: str | None,
                 position_required: bool) -> MultiStepModal:
    return MultiStepModal(title, [[field("full_name", "Name as on your student ID", 100, default=name),
                                   field("zid", "zID, e.g. z1234567", 8, default=zid),
                                   field("phone", "Phone number", 20, min_length=6, default=phone),
                                   field("position", "Position in the club", 100, default=position,
                                         required=position_required)]])


def bank_form(name: str | None, bsb: str | None, account_number: str | None, pay_id: str | None) -> MultiStepModal:
    return MultiStepModal("Bank details", [[field("account_name", "Account name", 100, default=name),
                                            field("bsb", "BSB, 6 digits", 7, default=bsb),
                                            field("account_number", "Account number, 4-10 digits", 12, default=account_number),
                                            field("pay_id", "PayID", 100, required=False, default=pay_id)]])


def membership_form(title: str | None, content: str | None, color: str | None) -> MultiStepModal:
    return MultiStepModal("Membership display", [[field("title", "Title", 256, default=title),
                                                  field("content", "Message, %d is the member count", 4000, long=True, default=content),
                                                  field("color", "Colour (hex)", 16, default=color)]])


def meeting_form() -> MultiStepModal:
    return MultiStepModal("Record meeting", [[field("title", "Meeting title", 200), field("date", "Date (YYYY-MM-DD)", 20),
                                              field("hours", "Hours, 0-24", 6)]])
