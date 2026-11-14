from datetime import date
from decimal import Decimal, InvalidOperation

from discord import Interaction, TextStyle, SelectOption
from discord.ui import TextInput, Modal, Label, Select
from dateutil import parser as dateparser

from typing import cast

from database import Transaction
from database.society import sydney_today


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:  # NOTE: dayfirst would read an ISO 2026-02-03 as 2 March
        return dateparser.parse(text, dayfirst=True).date()

EXPENSE_CATEGORY_LABELS = [
    "Food/Non-Alcoholic Drinks",
    "Equipment",
    "Booking/Venue Hire",
    "Merchandise",
    "Administrative Costs",
    "Alcohol",
    "Other",
    "Disposable Equipment"
]

INCOME_CATEGORY_LABELS = [
    "Sales",
    "Merchandise",
    "Arc Grants",
    "Membership fees",
    "Sponsorship",
    "Other"
]


class TransactionForm(Modal, title="Add Transaction"):
    """
    Modal for adding/editing a transaction,
    whoever calls it must use await TransactionForm.wait()
    """

    def __init__(
        self,
        *,
        transaction: Transaction
    ):
        super().__init__(timeout=900)

        self.date = TextInput(
            label="Date",
            placeholder="19/02/2026",
            default=transaction.date.strftime("%d/%m/%Y"),
        )
        
        self.cost = Label(
            text="Cost (AUD)",
            description="More than 2 decimal places will be rounded",
            component=TextInput(
                placeholder="4.20",
                default=str(transaction.amount),
            )
        )
        
        self.gst_amount = Label(
            text="GST (AUD)",
            description="More than 2 decimal places will be rounded",
            component=TextInput(
                placeholder="6.7",
                default=str(transaction.gst_amount),
            )
        )
        self.description = TextInput(
            label="Description",
            style=TextStyle.paragraph,
            max_length=4000,  # discord max, receipt item lists run long
            default=transaction.description,
        )

        self.category = Label(
            text="Category",
            component=Select(
                placeholder="Choose a category...",
                options=[
                    SelectOption(label=label, value=label,
                                 default=transaction.category == label)
                    for label in (EXPENSE_CATEGORY_LABELS if transaction.type == "DR" else INCOME_CATEGORY_LABELS)
                ]
            )
        )

        self.transaction = transaction
        self.submit_interaction: Interaction | None = None

        for item in (self.date, self.cost, self.gst_amount, self.description, self.category):
            self.add_item(item)

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer()
        self.stop()

    def compile_transaction(self) -> Transaction | str:
        if self.submit_interaction is None:  # timed out, inputs never got filled in
            return "The form timed out, nothing was changed."
        cost_component = cast(TextInput, self.cost.component)
        gst_component = cast(TextInput, self.gst_amount.component)
        category_component = cast(Select, self.category.component)

        return build_transaction(
            self.transaction,
            self.date.value,
            cost_component.value,
            gst_component.value,
            self.description.value,
            category_component.values[0],
            self.transaction.person)


class SupplierForm(Modal, title="Where was it bought?"):
    def __init__(self, default: str):
        super().__init__(timeout=600)
        self.supplier = TextInput(label="Supplier", max_length=500, default=default or None)
        self.submit_interaction: Interaction | None = None
        self.add_item(self.supplier)

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer()
        self.stop()


def build_transaction(base: Transaction, date_str: str, cost_str: str, gst_str: str,
                      description: str, category: str, person: str | None) -> Transaction | str:
    try:
        parsed_date = parse_date(date_str)
    except (dateparser.ParserError, OverflowError):
        return f"Couldn't parse date: `{date_str}`"

    if parsed_date > sydney_today():
        return "Date cannot be in the future."

    try:
        cost = Decimal(cost_str.strip().lstrip("$").replace(",", ""))
        gst = Decimal(gst_str.strip().lstrip("$").replace(",", "")) if gst_str.strip() else Decimal("0")
    except InvalidOperation:
        return "Cost and GST must be numbers, e.g. `89.50`"
    # Decimal happily parses "inf" and "NaN"
    if not (cost.is_finite() and gst.is_finite()) or abs(cost) >= 10**12 or abs(gst) >= 10**12:  # quantize raises on huge values
        return "Cost and GST must be numbers, e.g. `89.50`"
    if base.alcohol_amount > abs(cost):
        return f"The alcohol part (${base.alcohol_amount:.2f}) can't be more than the cost."

    return Transaction(
        _id=base.id,
        date=parsed_date,

        amount=cost,
        gst_amount=gst,
        description=description,
        category=category,
        type=base.type,
        portfolio=base.portfolio,
        receipt_id=base.receipt_id,
        event_id=base.event_id,
        person=person,
        settled=base.settled,
        alcohol_amount=base.alcohol_amount,
        foreign_amount=base.foreign_amount,
    )
