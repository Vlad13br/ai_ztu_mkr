from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.categories import is_excluded
from budget_bot.domain.limits import limit_spent

MONTHS_SHORT = ["січ", "лют", "бер", "кві", "тра", "чер", "лип", "сер", "вер", "жов", "лис", "гру"]
REST = "Решта"


@dataclass(frozen=True)
class PaceChart:
    series: list[tuple[date, int]]   # накопичені витрати по днях, коп.
    plan_end: int                    # скільки всього можна витратити до зарплати (без відкладання)
    start: date
    next_payday: date
    today: date
    pace: int                        # коп./день
    run_out: date | None


def cumulative_by_day(rows: Sequence[TxRow], start: date, today: date, tz: tzinfo,
                      exclude_descriptions: set[str] = frozenset()) -> list[tuple[date, int]]:
    """Накопичені нефіксовані витрати (без регулярних платежів) — так само, як рахує прогноз."""
    per_day: dict[date, int] = defaultdict(int)
    for r in rows:
        if is_excluded(r.category) or r.description in exclude_descriptions:
            continue
        per_day[datetime.fromtimestamp(r.time, tz).date()] -= r.amount
    series, total, day = [], 0, start
    while day <= today:
        total += per_day.get(day, 0)
        series.append((day, total))
        day += timedelta(days=1)
    return series


def limit_bars(period_rows: Sequence[TxRow], limits: dict[str, int]) -> list[tuple[str, int, int]]:
    spent = limit_spent(period_rows)
    bars = [(c, max(0, spent.get(c, 0)), lim) for c, lim in limits.items() if lim > 0]
    return sorted(bars, key=lambda b: -b[1] / b[2])


def category_bars(current: Sequence[TxRow], history: Sequence[TxRow], months: float, fraction: float = 1.0,
                  top: int = 8) -> list[tuple[str, int, int]]:
    """fraction — яка частина місяця минула: «зазвичай» рахуємо за стільки ж днів."""
    now, before = spent_by_category(current), spent_by_category(history)
    # менше місяця історії — «зазвичай» не показуємо: ділення на 0.2 міс роздуває сірі смуги в рази
    bars = [(c, v, int(before.get(c, 0) / months * fraction) if months >= 1 else 0)
            for c, v in now.items() if v > 0]
    return sorted(bars, key=lambda b: -b[1])[:top]


def monthly_stacks(months: Sequence[tuple[tuple[int, int], Sequence[TxRow]]], top_n: int = 5,
                   partial_last: bool = False) -> tuple[list[str], list[str], list[list[int]]]:
    per_month = [{c: v for c, v in spent_by_category(rows).items() if v > 0} for _, rows in months]
    totals: dict[str, int] = defaultdict(int)
    for m in per_month:
        for c, v in m.items():
            totals[c] += v
    top = [c for c, _ in sorted(totals.items(), key=lambda kv: -kv[1])[:top_n]]
    matrix = [[m.get(c, 0) for m in per_month] for c in top]
    rest = [sum(v for c, v in m.items() if c not in top) for m in per_month]
    if any(rest):
        top, matrix = top + [REST], matrix + [rest]
    labels = [MONTHS_SHORT[month - 1] for (_, month), _ in months]
    if partial_last and labels:
        labels[-1] += "*"
    return labels, top, matrix
