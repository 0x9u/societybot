import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation

from discord import Attachment, ButtonStyle, HTTPException, Interaction, SelectOption, TextStyle
from discord.ui import Button, FileUpload, Label, Modal, Select, TextInput, View, button

from utils.embeds import error_embed

DRAFT_SECONDS = 1800
# (guild, user, form title) -> (expires, answers)
# shortcut: memory only so bank details and the like never touch disk, a restart loses drafts, use redis if that matters
_drafts: dict[tuple[int | None, int, str], tuple[float, dict[str, str]]] = {}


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


class _Retry(View):
    def __init__(self, retry: Callable[[Interaction], Awaitable[None]]):
        super().__init__(timeout=DRAFT_SECONDS)
        self.retry = retry

    # not green or blurple: the test harness auto-presses those, and retrying would loop
    @button(label="Retry", emoji="🔁", style=ButtonStyle.secondary)
    async def again(self, interaction: Interaction, _: Button):
        await self.retry(interaction)

    async def on_error(self, interaction: Interaction, error: Exception, item) -> None:
        logging.error(f"Retrying a form failed: {error!r}", exc_info=error)
        target = interaction.extras.get("submit_interaction", interaction)
        send = target.followup.send if target.response.is_done() else target.response.send_message
        await send(embed=error_embed("Something went wrong, try again."), ephemeral=True)


class MultiStepModal:
    """Asks for more fields than one modal holds (5). Discord can't open a modal from a modal, so a Continue button
    sits between steps. `await send(interaction)`, then `await wait()`; `submit_interaction` is deferred and ephemeral,
    or None if they gave up. Answers are kept per user for 30 minutes: each step as it's submitted, and again if the
    caller reports a problem with `fail` or `keep`, so reopening the form comes back filled in."""
    TIMEOUT = 900  # a description takes a while to write

    def __init__(self, title: str, steps: list[list[TextInput | Label]]):
        self.title, self.steps = title, steps
        self.submit_interaction: Interaction | None = None
        self._done = asyncio.Event()
        self._prompt: tuple[Interaction, View] | None = None
        self._origin: Interaction | None = None
        self._key: tuple[int | None, int, str] | None = None
        self._answers: dict[str, str] = {}
        self._retry: Callable[[Interaction], Awaitable[None]] | None = None

    def _inputs(self, step: list[TextInput | Label] | None = None):
        fields = step if step is not None else [f for s in self.steps for f in s]
        return (f.component if isinstance(f, Label) else f for f in fields)

    def _restore(self) -> None:
        assert self._key is not None
        expires, answers = _drafts.get(self._key, (0.0, {}))
        if expires < time.monotonic():
            return
        self._answers = dict(answers)
        for item in self._inputs():
            if item.custom_id not in answers:
                continue
            if isinstance(item, TextInput):
                item.default = answers[item.custom_id] or None
            elif isinstance(item, Select):
                for option in item.options:
                    option.default = option.value == answers[item.custom_id]

    def keep(self) -> None:
        """Hold on to the answers after a problem that isn't reported through `fail`."""
        if self._key is None:
            return
        for key in [k for k, (expires, _) in _drafts.items() if expires < time.monotonic()]:
            del _drafts[key]
        _drafts[self._key] = (time.monotonic() + DRAFT_SECONDS, dict(self._answers))

    async def fail(self, message: str) -> None:
        """Report a problem with the answers on the submit interaction, and let them fix it without retyping."""
        assert self.submit_interaction is not None
        self.keep()
        view = _Retry(self._retry) if self._retry else None
        hint = "Press Retry to fix it, " if view else "Run this again to fix it, "
        await self.submit_interaction.followup.send(
            embed=error_embed(f"{message}\n\n{hint}your answers are saved for 30 minutes."),
            **({"view": view} if view else {}), ephemeral=True)

    async def send(self, interaction: Interaction, retry: Callable[[Interaction], Awaitable[None]] | None = None) -> None:
        self._origin, self._retry = interaction, retry
        self._key = (interaction.guild_id, interaction.user.id, self.title)
        self._restore()
        await interaction.response.send_modal(_Step(self, 0))

    async def wait(self) -> None:
        await self._done.wait()

    def _input(self, key: str):
        inputs = (f.component if isinstance(f, Label) else f for step in self.steps for f in step)
        return next(i for i in inputs if i.custom_id == key)

    def attachment(self, key: str) -> Attachment:
        return self._input(key).values[0]

    def __getitem__(self, key: str) -> str:
        found = self._input(key)
        if isinstance(found, Select):
            return found.values[0] if found.values else ""
        return found.value.strip()

    def optional(self, key: str) -> str | None:
        return self[key] or None

    async def _submitted(self, interaction: Interaction, index: int) -> None:
        for item in self._inputs(self.steps[index]):
            if isinstance(item, Select):
                self._answers[item.custom_id] = item.values[0] if item.values else ""
            elif isinstance(item, TextInput):
                self._answers[item.custom_id] = item.value
        self.keep()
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
        if self._key is not None:  # dropped unless the caller finds a problem, so a success doesn't prefill the next one
            _drafts.pop(self._key, None)
        self.submit_interaction = interaction
        if self._origin:  # so the global error handler can clear the spinner
            self._origin.extras["submit_interaction"] = interaction
        self._done.set()


class EventForm(MultiStepModal):
    def __init__(self):
        # fixed ids, drafts are matched on them
        self.name = TextInput(custom_id="name", label="Event name", max_length=200)
        self.description = TextInput(custom_id="description", label="Description", style=TextStyle.paragraph, max_length=4000)
        self.start_at = TextInput(custom_id="start_at", label="Start (YYYY-MM-DD HH:MM)", max_length=16)
        self.end_at = TextInput(custom_id="end_at", label="End (YYYY-MM-DD HH:MM)", max_length=16)
        self.expenditure = TextInput(custom_id="expenditure", label="Anticipated expenditure ($)", default="0", max_length=12)
        self.income = TextInput(custom_id="income", label="Anticipated income ($)", default="0", max_length=12)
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


YES_NO = [("Yes", "Yes"), ("No", "No")]


def content_form(ask_options: bool = False) -> MultiStepModal:
    """ask_options: also ask what the slash command takes as options, for the button panel."""
    return MultiStepModal("Content request", [
        [field("event_name", "Event name", 200), field("start", f"Event start {WHEN}", 16),
         field("end", f"Event end {WHEN}", 16, required=False),
         field("deadline", f"Content needed by {WHEN}", 16)],
        [field("key_points", "What should the post say?", 2000, long=True),
         field("notes", "Other notes", 1000, required=False, long=True)],
        *([[field("location", "Where is the event?", 200), choice("banner", "Need a banner?", YES_NO, default="Yes"),
            choice("blurb", "Need a blurb?", YES_NO, default="Yes"),
            choice("rubric_event", "Need a Rubric event?", YES_NO, default="No")]] if ask_options else [])])


def asset_form(categories: list[str]) -> MultiStepModal:
    return MultiStepModal("Asset grant", [
        [choice("category", "Arc's asset grant stream", [(c, c) for c in categories]),
         field("description", "What was bought and why", 500, long=True),
         field("quantity", "How many items were bought", 6),
         Label(text="Photo or design of the asset", component=FileUpload(custom_id="photo", min_values=1, max_values=1))],
        [field("long_term_aims", "Long-term aims (equipment, subs, training)", 1000, required=False, long=True),
         field("sale_price", "Merchandise: sale price per item ($)", 12, required=False),
         choice("printed", "Publications: is it printed?", YES_NO, default="No"),
         field("joint_with", "Other clubs that bought this with you", 500, required=False, long=True),
         field("notes", "Anything else for Arc", 1000, required=False, long=True)]])


def print_form() -> MultiStepModal:
    return MultiStepModal("Print request", [
        [Label(text="Print-ready PDF or Word file", component=FileUpload(custom_id="file", min_values=1, max_values=1)),
         field("copies", "Number of copies", 4), field("pages", "Pages per copy", 4),
         field("pickup", f"When you'll collect it {WHEN}", 16),
         field("details", "Details", 1000, required=False, long=True)],
        [choice("paper_size", "Paper size", [("A4", "A4"), ("A3", "A3")], default="A4"),
         choice("sides", "Sides", [("Single", "SINGLE"), ("Double", "DOUBLE")], default="SINGLE"),
         choice("colour", "Colour", [("Black and white", "BW"), ("Colour", "COLOUR")], default="BW")]])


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
