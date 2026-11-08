from discord import Interaction, TextStyle
from discord.ui import Modal, TextInput

from database import Transaction

from .transaction_form import build_transaction, EXPENSE_CATEGORY_LABELS, INCOME_CATEGORY_LABELS

MAX_TEXT_LENGTH = 4000

HEADER = (
    "# Remove the # from a line to edit that transaction.\n"
    "# n | date | amount | gst | category | person (- for none) | description\n"
)


def to_bulk_edit_text(transactions: list[Transaction]) -> str:
    return HEADER + "".join(
        f"# {i} | {t.date.strftime('%d/%m/%Y')} | {t.amount} | {t.gst_amount}"
        f" | {t.category} | {t.person or '-'} | {' '.join(t.description.split())}\n"  # one transaction per line
        for i, t in enumerate(transactions, 1)
    )


def parse_bulk_edit(text: str, transactions: list[Transaction]) -> tuple[list[Transaction], list[str]]:
    edited: dict[int, Transaction] = {}
    errors: list[str] = []

    for line_no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        parts = [part.strip() for part in line.split("|", 6)]
        if len(parts) != 7 or not parts[0].isdigit() or not 1 <= int(parts[0]) <= len(transactions):
            errors.append(f"Line {line_no}: expected `n | date | amount | gst | category | person | description`")
            continue

        n, date_str, amount, gst, category, person, description = parts
        index = int(n)
        base = transactions[index - 1]
        labels = EXPENSE_CATEGORY_LABELS if base.type == "DR" else INCOME_CATEGORY_LABELS

        if index in edited:
            errors.append(f"Line {line_no}: transaction {index} is edited more than once")
        elif category not in labels:
            errors.append(f"Line {line_no}: category must be one of {', '.join(labels)}")
        elif not description or len(description) > 200:
            errors.append(f"Line {line_no}: description must be 1-200 characters")
        elif len(person) > 50:
            errors.append(f"Line {line_no}: person must be at most 50 characters")
        else:
            result = build_transaction(base, date_str, amount, gst, description, category,
                                       None if person in ("", "-") else person)
            if isinstance(result, str):
                errors.append(f"Line {line_no}: {result}")
            else:
                edited[index] = result

    return list(edited.values()), errors


class BulkEditForm(Modal, title="Bulk edit transactions"):
    def __init__(self, text: str):
        super().__init__(timeout=900)

        self.text = TextInput(
            label="Uncomment lines to edit",
            style=TextStyle.paragraph,
            default=text,
            max_length=MAX_TEXT_LENGTH,
        )
        self.add_item(self.text)

        self.submit_interaction: Interaction | None = None

    async def on_submit(self, interaction: Interaction):
        self.submit_interaction = interaction
        await interaction.response.defer()
        self.stop()
