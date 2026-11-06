from decimal import Decimal, InvalidOperation
from datetime import date

from discord import Interaction, TextStyle, SelectOption
from discord.ui import TextInput, Modal, Label, Select
from dateutil import parser as dateparser

from typing import cast

from database import Transaction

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
        super().__init__()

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
            max_length=200,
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
        # validates everything before we commit it to our transactions

        try:
            parsed_date = dateparser.parse(self.date.value, dayfirst=True).date()
        except (dateparser.ParserError, OverflowError):
            return f"Couldn't parse date: `{self.date.value}`"

        if parsed_date > date.today():
            return "Date cannot be in the future."
        
        cost_component = cast(TextInput, self.cost.component)
        gst_component = cast(TextInput, self.gst_amount.component)

        try:
            cost = Decimal(cost_component.value.strip().lstrip("$"))
            gst = Decimal(gst_component.value.strip().lstrip(
                "$")) if gst_component.value else Decimal("0")
        except InvalidOperation:
            return "Cost and GST must be numbers, e.g. `89.50`"

        category_component = cast(Select, self.category.component)

        return Transaction(
            _id=self.transaction.id,
            date=parsed_date,

            amount=cost,
            gst_amount=gst,
            description=self.description.value,
            category=category_component.values[0],
            type=self.transaction.type,
            portfolio=self.transaction.portfolio,
            receipt_id=self.transaction.receipt_id,
            event_id=self.transaction.event_id,
            person=self.transaction.person,
            settled=self.transaction.settled
        )
