from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.big import counted, is_big
from budget_bot.domain.forecast import days_left

HABIT_WINDOW_DAYS = 90
MIN_HISTORY_DAYS = 30
ONE_OFF_FACTOR = 5        # дорожче за 5 «звичайних днів» — разова покупка, не звичка
RISK_MIN_EXCESS = 20_000  # 200 грн надлишку до зарплати
MAX_RISKY = 2


@dataclass(frozen=True)
class HabitForecast:
    safe_per_day: int          # скільки можна на день, щоб вкластися
    habit_per_day: int         # скільки зазвичай витрачаєш на день
    projected: int             # прогноз звичних витрат до зарплати
    overshoot: int             # projected − pool; < 0 — запас
    risky: tuple[str, ...]
    from_history: bool         # False — історії мало, темп за поточним періодом


def _day(r: TxRow, tz: tzinfo) -> date:
    return datetime.fromtimestamp(r.time, tz).date()


def _spending(rows: Sequence[TxRow], fixed: set[str]) -> list[TxRow]:
    """Лише щоденне: великі й разові мають свій запас (domain/big.py) і темп не роздувають."""
    return [r for r in counted(rows, fixed) if not is_big(r.category, r.amount)]


def _by(rows: Sequence[TxRow], key) -> dict:
    out: dict = defaultdict(int)
    for r in rows:
        out[key(r)] -= r.amount
    return out


def one_off_threshold(rows: Sequence[TxRow], tz: tzinfo) -> float | None:
    """Покупка дорожча за 5 «звичайних днів» — разова, не звичка (None — даних немає)."""
    nonzero = [v for v in _by(rows, lambda r: _day(r, tz)).values() if v > 0]
    return ONE_OFF_FACTOR * median(nonzero) if nonzero else None


def _projection(history: Sequence[TxRow], fixed: set[str], today: date, next_payday: date,
                period_pace: int, tz: tzinfo):
    days = days_left(today, next_payday)
    start = today - timedelta(days=HABIT_WINDOW_DAYS)
    in_window = [r for r in history if start <= _day(r, tz) < today]
    if in_window:
        start = max(start, min(_day(r, tz) for r in in_window))
    covered = [start + timedelta(days=i) for i in range((today - start).days)] if in_window else []

    spend = _spending(in_window, fixed)
    one_off = one_off_threshold(spend, tz)

    def usual(rows):
        return [r for r in rows if one_off is None or -r.amount <= one_off]

    spend = usual(spend)
    daily = _by(spend, lambda r: _day(r, tz))
    weekdays = [daily.get(d, 0) for d in covered if d.weekday() < 5]
    weekends = [daily.get(d, 0) for d in covered if d.weekday() >= 5]
    from_history = len(covered) >= MIN_HISTORY_DAYS and bool(weekdays) and bool(weekends)

    if from_history:
        wd, we = sum(weekdays) / len(weekdays), sum(weekends) / len(weekends)
        ahead = (today + timedelta(days=i) for i in range(days))
        projected = round(sum(we if d.weekday() >= 5 else wd for d in ahead))
    else:
        projected = max(0, period_pace) * days
    return max(0, projected), from_history, spend, covered, usual


def habit_forecast(history: Sequence[TxRow], period_rows: Sequence[TxRow], fixed: set[str],
                   today: date, period_start: date, next_payday: date, pool: int,
                   safe_per_day: int, period_pace: int, tz: tzinfo) -> HabitForecast:
    """pool — гроші на щоденне до зарплати (з поверненими сьогоднішніми), period_pace — щоденний темп періоду."""
    days = days_left(today, next_payday)
    projected, from_history, spend, covered, usual = _projection(history, fixed, today, next_payday,
                                                                 period_pace, tz)
    overshoot = projected - pool

    risky: tuple[str, ...] = ()
    if overshoot > 0:
        norm = {c: v / len(covered) for c, v in _by(spend, lambda r: r.category).items()} if from_history else {}
        elapsed = max(1, (today - period_start).days + 1)
        current = _by(usual(_spending(period_rows, fixed)), lambda r: r.category)
        excess = {c: (v / elapsed - norm.get(c, 0)) * days for c, v in current.items()}
        top = sorted((c for c, v in excess.items() if v >= RISK_MIN_EXCESS), key=lambda c: -excess[c])
        risky = tuple(top[:MAX_RISKY])
        if not risky and norm:
            biggest = max(norm, key=norm.get)
            risky = (biggest,) if norm[biggest] > 0 else ()
    return HabitForecast(safe_per_day, projected // days, projected, overshoot, risky, from_history)
