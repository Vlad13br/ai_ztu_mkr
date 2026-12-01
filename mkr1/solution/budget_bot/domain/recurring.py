from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow, shift_month
from budget_bot.domain.categories import INSTALLMENT, TAXES, UTILITIES, is_excluded
from budget_bot.domain.forecast import on_day

AMOUNT_TOLERANCE = 0.2  # ±20% від медіани
MIN_MONTHS = 2          # хоча б у 2 з 3 останніх повних місяців


@dataclass(frozen=True)
class RecurringCandidate:
    description: str
    category: str
    amount: int  # коп., додатне
    day: int


def detect_recurring(rows: Sequence[TxRow], today: date, tz: tzinfo) -> list[RecurringCandidate]:
    months = {shift_month(today.year, today.month, -k) for k in (1, 2, 3)}
    by_desc: dict[str, list[tuple[date, int, str]]] = defaultdict(list)
    for r in rows:
        if r.amount >= 0 or is_excluded(r.category):
            continue
        d = datetime.fromtimestamp(r.time, tz).date()
        if (d.year, d.month) in months:
            by_desc[r.description].append((d, -r.amount, r.category))

    found = []
    for desc, items in by_desc.items():
        per_month = Counter((d.year, d.month) for d, _, _ in items)
        if len(per_month) < MIN_MONTHS or max(per_month.values()) > 1:
            continue
        amounts = [a for _, a, _ in items]
        mid = int(median(amounts))
        if any(abs(a - mid) > mid * AMOUNT_TOLERANCE for a in amounts):
            continue
        day = int(median(d.day for d, _, _ in items))
        category = Counter(c for _, _, c in items).most_common(1)[0][0]
        found.append(RecurringCandidate(desc, category, mid, day))
    return sorted(found, key=lambda c: (c.day, c.description))


def _next_due(day: int, today: date) -> date:
    due = on_day(today.year, today.month, day)
    if due < today:
        y, m = shift_month(today.year, today.month, 1)
        due = on_day(y, m, day)
    return due


def next_due_after(day: int, today: date) -> date:
    """Найближчий строк після сьогодні — сьогоднішній вважаємо вже сплаченим."""
    return _next_due(day, today + timedelta(days=1))


PAID_EARLY_DAYS = 10  # платіж, зроблений до 10 днів раніше строку, закриває цей строк


def _due_dates(day: int, today: date, until: date) -> list[date]:
    dates, due = [], _next_due(day, today)
    while due < until:
        dates.append(due)
        y, m = shift_month(due.year, due.month, 1)
        due = on_day(y, m, day)
    return dates


PAID_LATE_DAYS = 20     # і до 20 днів пізніше (прострочений, але сплачений)
PAID_SHARE = 0.8        # оплатою вважаємо ≥ 80% суми — переказ 100 грн тому ж «Андрію» розстрочку не закриває


def installment_dues(p) -> list[date] | None:
    """Строки розстрочки з відомим терміном; None — термін не задано (звичайний регулярний платіж)."""
    first, total = getattr(p, "first_due", None), getattr(p, "total_payments", None)
    if not first or not total:
        return None
    start = date.fromisoformat(first)
    return [on_day(*shift_month(start.year, start.month, k), start.day) for k in range(total)]


def is_fixed_payment(p) -> bool:
    """Обов'язковий платіж (розстрочка, комуналка, податки, строковий) — це не привід «скасувати»."""
    return (getattr(p, "category", None) in {INSTALLMENT, UTILITIES, TAXES}
            or installment_dues(p) is not None or getattr(p, "total_payments", None) == 0)


def payments_left(p, today: date) -> int | None:
    """Скільки платежів розстрочки ще попереду (строк сьогодні вважаємо сплаченим)."""
    dues = installment_dues(p)
    return None if dues is None else sum(1 for d in dues if d > today)


MIN_PART_SHARE = 0.2   # частина оплати — від 20% суми


def _in_window(due: date, paid_on: date) -> bool:
    return -PAID_EARLY_DAYS <= (paid_on - due).days <= PAID_LATE_DAYS


def is_paid(due: date, payments_done: Sequence[tuple[date, int]], amount: int) -> bool:
    covered = sum(a for d, a in payments_done if _in_window(due, d))
    return covered >= amount * PAID_SHARE


def finished_installments(payments: Sequence, paid: Mapping[str, Sequence[tuple[date, int]]],
                          today: date) -> list:
    """Розстрочки, чий останній строк минув і сплачений (або минуло вікно запізнення — тоді не тримаємо вічно)."""
    done = []
    for p in payments:
        dues = installment_dues(p)
        if dues is None or today < dues[-1]:
            continue
        last = dues[-1]
        if is_paid(last, paid.get(p.description, ()), p.amount) or (today - last).days > PAID_LATE_DAYS:
            done.append(p)
    return done


def upcoming_items(payments: Sequence, paid: Mapping[str, Sequence[tuple[date, int]]], today: date,
                   next_payday: date, period_start: date | None = None) -> list[tuple[str, int]]:
    """Несплачені строки підтверджених платежів до зарплати: [(назва, сума коп.)], кожен строк — окремо.
    paid: опис → [(дата, сума коп.)] оплат (з запасом PAID_EARLY_DAYS до початку періоду).
    period_start: строки з початку періоду теж рахуються — прострочений і несплачений платіж лишається в резерві."""
    items = []
    for p in payments:
        unused = sorted(paid.get(p.description, ()))   # кожна оплата закриває лише один строк
        dues = installment_dues(p)
        for due in _due_dates(p.day, period_start or today, next_payday):
            if dues is not None and not dues[0] <= due <= dues[-1]:
                continue   # розстрочка ще не почалась або вже виплачена
            mine = [x for x in unused if _in_window(due, x[0])]
            covered = sum(a for _, a in mine)
            if covered >= p.amount * PAID_SHARE:
                unused = [x for x in unused if x not in mine]
            else:
                # частково сплачене (половина оренди) — у резерві лише решта; дрібний переказ тій самій людині — не частина
                part = sum(a for _, a in mine if a >= p.amount * MIN_PART_SHARE)
                if p.amount - part > 0:
                    items.append((p.description, p.amount - part))
    return items


def upcoming_total(payments: Sequence, paid: Mapping[str, Sequence[tuple[date, int]]], today: date,
                   next_payday: date, period_start: date | None = None) -> int:
    """Сума підтверджених платежів до зарплати, ще не сплачених (див. upcoming_items)."""
    return sum(a for _, a in upcoming_items(payments, paid, today, next_payday, period_start))


NEW_DAYS = 90            # перша оплата за останні 3 місяці — «нове» списання
NEW_MIN_HISTORY = 120    # але лише якщо історія довша — інакше «новим» було б усе


def new_recurring(payments: Sequence, rows: Sequence[TxRow], today: date, tz: tzinfo) -> set[int]:
    if not rows:
        return set()
    day = lambda r: datetime.fromtimestamp(r.time, tz).date()  # noqa: E731
    if (today - min(day(r) for r in rows)).days < NEW_MIN_HISTORY:
        return set()
    found = set()
    for p in payments:
        if p.confirmed is False:
            continue
        names = set(p.names()) if hasattr(p, "names") else {p.description}
        first = min((day(r) for r in rows if r.amount < 0 and r.description in names), default=None)
        if first is not None and (today - first).days <= NEW_DAYS:
            found.add(p.id)
    return found
