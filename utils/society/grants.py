from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from decimal import Decimal

from config import ArcConfig, ArcTier


@dataclass
class GrantSummary:
    tier: ArcTier
    members: int
    received: Decimal  # grant income already recorded this year
    expenses: Decimal  # every expense this year, committed or not
    pending_claims: Decimal
    share: Decimal
    warn_at: Decimal

    @property
    def limit(self) -> Decimal:
        return Decimal(self.tier.annual_grant_limit)

    @property
    def remaining(self) -> Decimal:
        return self.limit - self.received

    @property
    def projected(self) -> Decimal:
        # what this year's spending should attract in grants, never less than what's already come in
        return max(self.received, ((self.expenses + self.pending_claims) * self.share).quantize(Decimal("0.01")))

    @property
    def uncovered(self) -> Decimal:
        return max(Decimal("0"), self.projected - self.limit)

    @property
    def level(self) -> str:
        if self.received >= self.limit or self.projected > self.limit:
            return "over"
        return "warn" if self.projected >= self.limit * self.warn_at else "ok"


def summarise(transactions, pending_claims, year: int, fy_label, tier: ArcTier, members: int,
              arc: ArcConfig) -> GrantSummary:
    # all transactions in the year, so event spending counts before it's committed
    in_year = [t for t in transactions if fy_label(t.date) == year]
    return GrantSummary(
        tier=tier, members=members,
        received=sum((t.amount for t in in_year if t.type == "CR" and t.category == arc.grant_category), Decimal("0")),
        expenses=sum((t.amount for t in in_year if t.type == "DR"), Decimal("0")),
        pending_claims=sum((c.amount for c in pending_claims if fy_label(c.expense_date) == year), Decimal("0")),
        share=Decimal(str(arc.grant_expense_share)), warn_at=Decimal(str(arc.grant_warn_at)))

def claim_warning(summary: GrantSummary, amount: Decimal) -> str | None:
    # what an extra expense does to the grant budget, None if it's comfortably within it
    after = max(summary.received, summary.projected + (amount * summary.share).quantize(Decimal("0.01")))
    if summary.received >= summary.limit:
        return (f":warning: This year's Arc grant allowance (${summary.limit:,.0f}, {summary.tier.name}) is used up, "
                f"Arc won't help cover this expense.")
    if after > summary.limit:
        return (f":warning: Spending this year now needs about ${after:,.0f} in Arc grants, but the {summary.tier.name} "
                f"limit is ${summary.limit:,.0f}. Around ${after - summary.limit:,.0f} won't be covered.")
    if after >= summary.limit * summary.warn_at:
        return (f":warning: Spending this year uses about {after / summary.limit:.0%} of the ${summary.limit:,.0f} "
                f"Arc grant allowance.")
    return None


# question/option ids and conditional logic read off the live form on 2026-11-08
ACTIVITY_GRANT_FORM_ID = 5418
GRANT_CATEGORIES = ["Class/Training/Workshop", "Competition", "Fundraising", "Games", "Health", "Information Session",
                    "Meet and Greet", "Meeting", "Networking", "Online", "Outdoors", "Performance",
                    "Presentation/Lecture", "Religious", "Social Event", "Sport", "Training"]
RECEIPT_TEXT_COLUMN, RECEIPT_FILE_COLUMN = "31832", "31833"
OVERSEAS_TEXT_COLUMN, OVERSEAS_FILE_COLUMN = "31825", "31826"


@dataclass
class GrantEvidence:
    event_id: int
    event_name: str
    event_start: datetime
    event_end: datetime
    description: str
    category: str
    contact_name: str
    contact_email: str
    arc_members: int
    attendees: int
    attendance_fees: str
    attendance_url: str
    photo_url: str
    expenditure: Decimal  # every expense, alcohol included
    expenditure_gst: Decimal  # GST on the non-alcohol part only
    income: Decimal
    breakdown_url: str
    marketing_url: str
    receipts: list[tuple[str, str]]  # (description, file url)
    joint_with: str | None = None
    alcohol: Decimal = Decimal("0")
    # (description, original currency amount, AUD charged, receipt url or None)
    overseas: list[tuple[str, str, Decimal, str | None]] = field(default_factory=list)


def activity_grant_answers(e: GrantEvidence) -> dict[str, str | list[dict[str, Any]]]:
    when = f"{e.event_start:%Y-%m-%d %H:%M:%S} - {e.event_end:%Y-%m-%d %H:%M:%S}"
    a: dict[str, str | list[dict[str, Any]]] = {
        "44598": e.contact_name, "44599": e.contact_email, "47101": e.description[:500] or e.event_name,
        "44601": [{"optionId": str(e.event_id), "value": f"{e.event_name}: {when}"}],
        "47099": e.category, "44609": "Yes" if e.joint_with else "No",
        "44639": str(e.arc_members), "44640": str(e.attendees),
        "44641": e.attendance_url, "44642": e.photo_url, "44643": e.attendance_fees,
        "44661": "Arc has the right",
    }
    if e.joint_with:
        a["44610"] = e.joint_with
    money = max(e.expenditure, e.income)
    a["44645"] = "No" if money <= 0 else "$1-200" if money <= 200 else "$200+"
    if money > 0:
        a |= {"44647": f"{e.expenditure - e.alcohol:.2f}", "44648": f"{e.expenditure_gst:.2f}",
              "44650": "Yes" if e.overseas else "No",
              "44653": "Yes" if e.income > 0 else "No", "44655": e.breakdown_url, "44657": e.marketing_url}
        if e.income > 0:
            a["44654"] = f"{e.income:.2f}"
        if e.alcohol > 0:
            a["44649"] = f"{e.alcohol:.2f}"
        if e.overseas:
            a["44652"] = "\n".join(f"{text}: {foreign} was charged as ${aud:.2f} AUD" for text, foreign, aud, _ in e.overseas)
            rows = [(text, url) for text, _, _, url in e.overseas if url]
            if rows:
                a["44651"] = [{"optionId": column, "value": value, "rowId": row}
                              for row, (text, url) in enumerate(rows)
                              for column, value in ((OVERSEAS_TEXT_COLUMN, text), (OVERSEAS_FILE_COLUMN, url))]
        if e.receipts:
            a["44656"] = [{"optionId": column, "value": value, "rowId": row}
                          for row, (text, url) in enumerate(e.receipts)
                          for column, value in ((RECEIPT_TEXT_COLUMN, text), (RECEIPT_FILE_COLUMN, url))]
    return a


# question/option ids read off the live form on 2026-11-08
ASSET_GRANT_FORM_ID = 5419
ASSET_CATEGORIES = ["Equipment", "Merchandise", "Publication", "Digital Subscription", "Training"]
ASSET_AIMS_CATEGORIES = ("Equipment", "Digital Subscription", "Training")


@dataclass
class AssetEvidence:
    description: str
    category: str
    contact_name: str
    contact_email: str
    quantity: int
    total: Decimal
    gst: Decimal
    photo: tuple[str, str]  # (file name, url)
    receipt: tuple[str, str]  # (description, url)
    joint_with: str | None = None
    long_term_aims: str | None = None
    sale_price: Decimal | None = None  # merchandise sold to members, per item
    printed: bool = False
    foreign_amount: str | None = None
    notes: str | None = None


def asset_grant_answers(e: AssetEvidence) -> dict[str, str | list[dict[str, Any]]]:
    a: dict[str, str | list[dict[str, Any]]] = {
        "47104": e.description, "44706": e.contact_name, "44707": e.contact_email, "47102": e.category,
        "44715": "Yes" if e.joint_with else "No", "44717": str(e.quantity),
        "47105": f"{e.total:.2f}", "44721": f"{e.gst:.2f}", "44722": "Yes" if e.foreign_amount else "No",
        "47545": [{"optionId": "102630", "value": e.photo[0], "rowId": 0},
                  {"optionId": "102631", "value": e.photo[1], "rowId": 0}],
        "44727": [{"optionId": "31944", "value": e.receipt[0], "rowId": 0},
                  {"optionId": "31945", "value": e.receipt[1], "rowId": 0}],
        "44729": "Arc has the right",
    }
    if e.joint_with:
        a["44716"] = e.joint_with
    if e.category == "Publication":
        a["44718"] = "Yes - printed" if e.printed else "No - online only"
    if e.category == "Merchandise":
        a["44719"] = f"{e.sale_price or 0:.2f}"
    if e.category in ASSET_AIMS_CATEGORIES and e.long_term_aims:
        a["44720"] = e.long_term_aims
    if e.foreign_amount:
        a["44723"] = f"{e.foreign_amount} was charged as ${e.total:.2f} AUD"
    if e.notes:
        a["46208"] = e.notes
    return a
