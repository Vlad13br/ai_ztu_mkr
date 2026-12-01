import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median

from budget_bot.domain.analytics import TxRow, shift_month
from budget_bot.domain.big import counted, is_big
from budget_bot.domain.categories import SAVINGS, is_excluded
from budget_bot.domain.money import own_funds

JAR_WITHDRAW_PREFIXES = ("з банки",)
MIN_PERIOD_DAYS = 15     # зарплата раз на місяць: наступна — не раніше ніж через 15 днів
FRESH_SALARY_DAYS = 45   # старіша зарплата вже не визначає поточний період
SALARY_MIN_GAP = 20      # друге надходження раніше — бонус/компенсація, не нова зарплата
LATE_BUFFER_DAYS = 3     # зарплата затримується: ділимо гроші на 3 дні, а не віддаємо все «на сьогодні»
INTERVAL_RANGE = (28, 31)


@dataclass(frozen=True)
class PayPeriod:
    start: date
    next_payday: date
    late: bool  # очікувана дата минула, а зарплати ще немає


@dataclass(frozen=True)
class Forecast:
    pace: int             # дискреційні витрати на день, коп.
    projected_left: int   # скільки лишиться до зарплати на цьому темпі
    run_out: date | None  # коли закінчаться гроші, якщо не вистачить


def on_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def salary_paydays(salary_dates: Sequence[date]) -> list[date]:
    paydays: list[date] = []
    for d in sorted(set(salary_dates)):
        if not paydays or (d - paydays[-1]).days >= SALARY_MIN_GAP:
            paydays.append(d)
    return paydays


def _typical_interval(paydays: Sequence[date]) -> int | None:
    gaps = [(b - a).days for a, b in zip(paydays, paydays[1:])][-6:]
    if not gaps:
        return None
    low, high = INTERVAL_RANGE
    return min(high, max(low, int(median(gaps))))


def _next_after(start: date, day: int) -> date:
    candidate = on_day(start.year, start.month, day)
    while candidate <= start + timedelta(days=MIN_PERIOD_DAYS):
        y, m = shift_month(candidate.year, candidate.month, 1)
        candidate = on_day(y, m, day)
    return candidate


def pay_period(today: date, salary_dates: Sequence[date], fallback_day: int) -> PayPeriod:
    paydays = [d for d in salary_paydays(salary_dates) if d <= today]
    last = paydays[-1] if paydays else None
    if last is not None and (today - last).days <= FRESH_SALARY_DAYS:
        start = last
        # інтервал між зарплатами не ламається на межі місяця, але 30 днів у 31-денному місяці «поспішає»;
        # беремо пізнішу з двох оцінок: обережніше ділити гроші на більше днів, ніж передчасно кричати «запізнюється»
        interval = _typical_interval(paydays)
        # звичний день місяця за останніми зарплатами: ранній прихід (перед вихідними) не зсуває наступну
        same_day = _next_after(start, int(median(d.day for d in paydays[-3:])))
        nxt = max(start + timedelta(days=interval), same_day) if interval else same_day
    else:
        this_month = on_day(today.year, today.month, fallback_day)
        if today >= this_month:
            start = this_month
        else:
            y, m = shift_month(today.year, today.month, -1)
            start = on_day(y, m, fallback_day)
        nxt = _next_after(start, fallback_day)
    if nxt <= today:
        # у сам день зарплати зранку вона ще може прийти — «запізнюється» лише з наступного дня
        return PayPeriod(start, today + timedelta(days=LATE_BUFFER_DAYS), late=nxt < today)
    return PayPeriod(start, nxt, late=False)


def days_left(today: date, next_payday: date) -> int:
    return max(1, (next_payday - today).days)


def available_funds(cards: Sequence[tuple[int, int, int]], usd_rate: float | None) -> tuple[int, bool]:
    total, missing = 0, False
    for balance, credit_limit, currency in cards:
        own = own_funds(balance, credit_limit)
        if currency == 980:
            total += own
        elif currency == 840 and usd_rate:
            total += round(own * usd_rate)
        elif own:
            missing = True
    return total, missing


def forecast(today: date, period_start: date, next_payday: date, available: int,
             spent_period: int, upcoming: int, savings_left: int) -> Forecast:
    """spent_period — усі нефіксовані витрати періоду (продукти теж), без підтверджених регулярних."""
    elapsed = max(1, (today - period_start).days + 1)
    pace = max(0, spent_period) // elapsed
    free = available - upcoming - savings_left
    projected = free - pace * days_left(today, next_payday)
    run_out = None
    if free <= 0:
        run_out = today
    elif projected < 0 and pace > 0:
        run_out = today + timedelta(days=free // pace)
    return Forecast(pace, projected, run_out)


CANCEL_PREFIX = "скасування. "


def daily_spent(rows: Sequence[TxRow], fixed_descriptions: set[str] = frozenset()) -> int:
    """Щоденні покупки (без великих і без повернень): повернення вже в балансі й ділиться на всі дні, а не йде
    «на сьогодні». Виняток — скасування тієї ж покупки (та сама назва й сума) серед цих рядків: покупки ніби й не було."""
    cancels = [(r.description.lower().removeprefix(CANCEL_PREFIX), r.amount) for r in rows
               if r.amount > 0 and r.description.lower().startswith(CANCEL_PREFIX)]
    total = 0
    for r in counted(rows, fixed_descriptions):
        if r.amount < 0 and not is_big(r.category, r.amount):
            key = (r.description.lower(), -r.amount)
            if key in cancels:
                cancels.remove(key)
            else:
                total -= r.amount
    return total


def saved_amount(rows: Sequence[TxRow]) -> int:
    """Відкладено чисто: поповнення банок мінус зняте з банок (не менше нуля)."""
    put = -sum(r.amount for r in rows if r.category == SAVINGS and r.amount < 0)
    taken = sum(r.amount for r in rows if r.amount > 0 and r.description.lower().startswith(JAR_WITHDRAW_PREFIXES))
    return max(0, put - taken)


def variable_spent(rows: Sequence[TxRow], fixed_descriptions: set[str]) -> int:
    return -sum(r.amount for r in rows
                if not is_excluded(r.category) and r.description not in fixed_descriptions and not r.planned)


def budget_spent(rows: Sequence[TxRow]) -> int:
    """Скільки з введеної зарплати вже пішло (виключені категорії, зокрема податки, не рахуються)."""
    return -sum(r.amount for r in rows if not is_excluded(r.category))
