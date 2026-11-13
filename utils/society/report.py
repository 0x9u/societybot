import io
from collections import defaultdict
from decimal import Decimal

from matplotlib.figure import Figure  # NOTE: not pyplot, its global state isnt safe across the worker threads reports run in
import pandas as pd

from utils.society.arc_ie import MONEY
from utils.spreadsheets import fit_columns

MONEY_COLUMNS = {"Income", "Expenses", "Net", "Budget", "Spent", "Pending claims", "Amount"}

# reference palette (validated, blue/orange pass every cvd and contrast check on this surface)
SURFACE = "#fcfcfb"
TEXT, TEXT_2, GRID = "#0b0b0b", "#52514e", "#e6e5e1"
INCOME, EXPENSE = "#2a78d6", "#eb6834"
# status colours are only ever paired with a label
STATUS = {"PENDING_APPROVAL": "#8a8984", "REIMBURSED": "#0ca30c", "REIMBURSEMENT_PENDING": "#fab219", "REJECTED": "#d03b3b"}
STATUS_LABEL = {"PENDING_APPROVAL": "Awaiting acceptance", "REIMBURSED": "Reimbursed", "REIMBURSEMENT_PENDING": "Pending", "REJECTED": "Rejected"}


def _figure(height: float = 4.2):
    fig = Figure(figsize=(9, height), dpi=150)
    ax = fig.subplots()
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=TEXT_2, labelsize=9, length=0)
    return fig, ax

def _money(value: float) -> str:
    return f"${value:,.0f}" if abs(value) >= 100 else f"${value:,.2f}"

def _axis_money(value: float, _=None) -> str:
    # axis ticks stay whole dollars so they line up
    return f"${value:,.0f}"

def _png(fig) -> io.BytesIO:
    buffer = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buffer, format="png", facecolor=SURFACE)
    buffer.seek(0)
    return buffer

def _title(ax, title: str, subtitle: str = ""):
    ax.set_title(title, loc="left", color=TEXT, fontsize=13, fontweight="bold", pad=18)
    if subtitle:
        ax.text(0, 1.02, subtitle, transform=ax.transAxes, color=TEXT_2, fontsize=9)


def monthly(transactions) -> list[tuple[str, float, float]]:
    # (month, income, expenses) in date order
    totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for t in sorted(transactions, key=lambda t: t.date):
        totals[t.date.strftime("%b %Y")][0 if t.type == "CR" else 1] += float(t.amount)
    return [(m, i, e) for m, (i, e) in totals.items()]

def by_category(transactions, kind: str) -> list[tuple[str, float]]:
    totals: dict[str, float] = defaultdict(float)
    for t in transactions:
        if t.type == kind:
            totals[t.category] += float(t.amount)
    return sorted(totals.items(), key=lambda kv: kv[1], reverse=True)

def claim_totals(claims) -> list[tuple[str, int, float]]:
    # (status, count, amount) for each claim status that has any
    rows = []
    for status in STATUS:
        matching = [c for c in claims if c.status == status]
        if matching:
            rows.append((status, len(matching), float(sum((c.amount for c in matching), Decimal("0")))))
    return rows


def monthly_chart(rows: list[tuple[str, float, float]], title: str) -> io.BytesIO:
    fig, ax = _figure()
    xs = range(len(rows))
    width = 0.38
    # 2px surface gap between paired bars
    ax.bar([x - width / 2 for x in xs], [r[1] for r in rows], width, color=INCOME, label="Income",
           edgecolor=SURFACE, linewidth=2)
    ax.bar([x + width / 2 for x in xs], [r[2] for r in rows], width, color=EXPENSE, label="Expenses",
           edgecolor=SURFACE, linewidth=2)
    ax.set_xticks(list(xs), [r[0] for r in rows], rotation=0 if len(rows) <= 6 else 45, ha="center" if len(rows) <= 6 else "right")
    ax.yaxis.set_major_formatter(_axis_money)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    income, expenses = sum(r[1] for r in rows), sum(r[2] for r in rows)
    _title(ax, title, f"Income {_money(income)} · Expenses {_money(expenses)} · Net {_money(income - expenses)}")
    ax.legend(frameon=False, loc="upper right", labelcolor=TEXT_2, fontsize=9, ncols=2,
              bbox_to_anchor=(1, 1.1))
    return _png(fig)

def category_chart(rows: list[tuple[str, float]], title: str, colour: str) -> io.BytesIO:
    fig, ax = _figure(max(2.5, 0.45 * len(rows) + 1.2))
    names, values = [r[0] for r in rows][::-1], [r[1] for r in rows][::-1]
    bars = ax.barh(names, values, color=colour, height=0.6, edgecolor=SURFACE, linewidth=2)
    # values sit at the bar ends in text colour, the bar has the hue
    ax.bar_label(bars, labels=[_money(v) for v in values], padding=4, color=TEXT, fontsize=9)
    ax.xaxis.set_visible(False)
    ax.spines["bottom"].set_visible(False)
    ax.tick_params(axis="y", colors=TEXT)
    ax.set_xlim(0, max(values) * 1.18)
    _title(ax, title, f"Total {_money(sum(values))}")
    return _png(fig)

def budget_chart(rows, title: str) -> io.BytesIO:
    # rows from budget_rows(), (category, budget, spent, pending)
    rows = [r for r in rows if r[1] is not None]
    fig, ax = _figure(max(2.5, 0.6 * len(rows) + 1.4))
    names = [r[0] for r in rows][::-1]
    budget = [float(r[1]) for r in rows][::-1]
    spent = [float(r[2] + r[3]) for r in rows][::-1]
    ys = range(len(rows))
    ax.barh([y + 0.2 for y in ys], budget, 0.38, color=INCOME, label="Budget", edgecolor=SURFACE, linewidth=2)
    spent_bars = ax.barh([y - 0.2 for y in ys], spent, 0.38, color=EXPENSE, label="Spent (incl. pending claims)",
                         edgecolor=SURFACE, linewidth=2)
    pct = [f"{_money(s)} ({s / b:.0%})" if b else _money(s) for s, b in zip(spent, budget)]
    ax.bar_label(spent_bars, labels=pct, padding=4, color=TEXT, fontsize=8)
    ax.set_yticks(list(ys), names, color=TEXT)
    ax.xaxis.set_major_formatter(_axis_money)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_xlim(0, max(budget + spent) * 1.25)
    _title(ax, title)
    # above the plot so it cant cover a bar's label
    ax.legend(frameon=False, loc="lower right", labelcolor=TEXT_2, fontsize=9, ncols=2, bbox_to_anchor=(1, 1.0))
    return _png(fig)

def claims_chart(rows: list[tuple[str, int, float]], title: str) -> io.BytesIO:
    fig, ax = _figure(max(2.2, 0.55 * len(rows) + 1.2))
    names = [STATUS_LABEL[r[0]] for r in rows][::-1]
    amounts = [r[2] for r in rows][::-1]
    bars = ax.barh(names, amounts, color=[STATUS[r[0]] for r in rows][::-1], height=0.6,
                   edgecolor=SURFACE, linewidth=2)
    # status colour never stands alone, label says what it means
    ax.bar_label(bars, labels=[f"{_money(a)} · {n} claim{'s' * (n != 1)}" for a, n in
                               zip(amounts, [r[1] for r in rows][::-1])], padding=4, color=TEXT, fontsize=9)
    ax.xaxis.set_visible(False)
    ax.spines["bottom"].set_visible(False)
    ax.tick_params(axis="y", colors=TEXT)
    ax.set_xlim(0, max(amounts) * 1.45)
    _title(ax, title)
    return _png(fig)


def report_sheet(months, income_categories, expense_categories, budget, claims) -> io.BytesIO:
    # same numbers as the charts, as a table for the treasurer report
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(months, columns=["Month", "Income", "Expenses"]).assign(
            Net=lambda d: d["Income"] - d["Expenses"]).to_excel(writer, sheet_name="Monthly", index=False)
        pd.DataFrame(income_categories, columns=["Category", "Income"]).to_excel(writer, sheet_name="Income", index=False)
        pd.DataFrame(expense_categories, columns=["Category", "Expenses"]).to_excel(writer, sheet_name="Expenses", index=False)
        pd.DataFrame([(c, float(b) if b is not None else None, float(s), float(p)) for c, b, s, p in budget],
                     columns=["Category", "Budget", "Spent", "Pending claims"]).to_excel(writer, sheet_name="Budget", index=False)
        pd.DataFrame([(STATUS_LABEL[s], n, a) for s, n, a in claims],
                     columns=["Status", "Claims", "Amount"]).to_excel(writer, sheet_name="Claims", index=False)
        for ws in writer.sheets.values():
            fit_columns(ws, dict.fromkeys(MONEY_COLUMNS, MONEY))
    buffer.seek(0)
    return buffer
