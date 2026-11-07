from dataclasses import dataclass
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
        return (f"⚠️ This year's Arc grant allowance (${summary.limit:,.0f}, {summary.tier.name}) is used up, "
                f"Arc won't help cover this expense.")
    if after > summary.limit:
        return (f"⚠️ Spending this year now needs about ${after:,.0f} in Arc grants, but the {summary.tier.name} "
                f"limit is ${summary.limit:,.0f}. Around ${after - summary.limit:,.0f} won't be covered.")
    if after >= summary.limit * summary.warn_at:
        return (f"⚠️ Spending this year uses about {after / summary.limit:.0%} of the ${summary.limit:,.0f} "
                f"Arc grant allowance.")
    return None
