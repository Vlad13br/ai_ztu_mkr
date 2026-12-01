import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo

from budget_bot.domain.categories import SAVINGS, is_excluded


@dataclass(frozen=True)
class TxRow:
    time: int
    amount: int
    category: str
    description: str
    cashback: int
    intent: str | None = None
    id: str = ""
    mcc: int = 0
    planned: bool = False   # привʼязана до плану покупки — гроші були зарезервовані заздалегідь
    worth: str | None = None  # yes / no — чи була покупка варта своїх грошей


@dataclass(frozen=True)
class CategoryLine:
    category: str
    spent: int
    share: float
    avg_prev: int | None


@dataclass(frozen=True)
class MonthReport:
    year: int
    month: int
    total_spent: int
    prev_avg_total: int | None
    categories: list[CategoryLine]
    top_merchants: list[tuple[str, int]]
    saved: int
    cashback: int


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def month_bounds(year: int, month: int, tz: tzinfo) -> tuple[int, int]:
    ny, nm = shift_month(year, month, 1)
    start = datetime(year, month, 1, tzinfo=tz)
    end = datetime(ny, nm, 1, tzinfo=tz)
    return int(start.timestamp()), int(end.timestamp())


def parse_month_arg(arg: str | None, today: date) -> tuple[int, int]:
    arg = (arg or "").strip()
    if not arg:
        return today.year, today.month
    if m := re.fullmatch(r"(\d{1,2})", arg):
        month = int(m.group(1))
        year = today.year if month <= today.month else today.year - 1
    elif m := re.fullmatch(r"(\d{4})-(\d{1,2})", arg):
        year, month = int(m.group(1)), int(m.group(2))
    elif m := re.fullmatch(r"(\d{1,2})\.(\d{4})", arg):
        month, year = int(m.group(1)), int(m.group(2))
    else:
        raise ValueError(arg)
    if not 1 <= month <= 12 or not 2000 <= year <= 2100:
        raise ValueError(arg)
    return year, month


def spent_by_category(rows: Sequence[TxRow]) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for r in rows:
        if not is_excluded(r.category):
            totals[r.category] -= r.amount
    return totals


def build_report(
    year: int, month: int, current: Sequence[TxRow], previous: Sequence[Sequence[TxRow]]
) -> MonthReport:
    by_cat = spent_by_category(current)
    total = sum(v for v in by_cat.values() if v > 0)

    prev_months = [spent_by_category(rows) for rows in previous if rows]

    def avg(category: str | None) -> int | None:
        if not prev_months:
            return None
        if category is None:
            return sum(sum(v for v in m.values() if v > 0) for m in prev_months) // len(prev_months)
        return sum(m.get(category, 0) for m in prev_months) // len(prev_months)

    lines = [
        CategoryLine(cat, spent, spent / total if total else 0.0, avg(cat))
        for cat, spent in sorted(by_cat.items(), key=lambda kv: (-kv[1], kv[0]))
        if spent > 0
    ]

    merchants: dict[str, int] = defaultdict(int)
    for r in current:
        if not is_excluded(r.category):
            merchants[r.description] -= r.amount
    top = sorted(((m, v) for m, v in merchants.items() if v > 0), key=lambda kv: (-kv[1], kv[0]))[:5]

    saved = -sum(r.amount for r in current if r.category == SAVINGS and r.amount < 0)
    cashback = sum(r.cashback for r in current)
    return MonthReport(year, month, total, avg(None), lines, top, saved, cashback)
