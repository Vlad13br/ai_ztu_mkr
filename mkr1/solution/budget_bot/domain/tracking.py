"""Перевірка «спробую»: скільки фактично змінилось за 30 днів — порівняно зі звичним, а не «завдяки боту»."""
from collections.abc import Sequence
from datetime import datetime, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.anomalies import shop_key
from budget_bot.domain.forecast import saved_amount
from budget_bot.domain.money import fmt_uah
from budget_bot.domain.structure import SMALL, is_counted

WINDOW_DAYS = 30
SPENDING_TARGETS = ("category", "shop", "small", "weekend")


def _uah(kop: int) -> str:
    return fmt_uah(int(kop / 100) * 100)   # без копійок, до нуля


def target_spent(rows: Sequence[TxRow], target_kind: str, name: str, category: str | None, tz: tzinfo) -> int:
    key = shop_key(name) if target_kind == "shop" else None

    def hit(r: TxRow) -> bool:
        if target_kind == "category":
            return r.category == category
        if target_kind == "shop":
            return r.category == category and shop_key(r.description) == key
        if target_kind == "small":
            return -r.amount <= SMALL
        return datetime.fromtimestamp(r.time, tz).weekday() >= 5      # weekend

    return -sum(r.amount for r in rows if is_counted(r) and hit(r))


def covered_monthly(history: Sequence[TxRow], start_ts: int, value) -> int | None:
    """Звичне за 30 днів: медіана повністю покритих даними 30-денних відрізків перед start_ts (до трьох).
    Історії менше місяця — масштабуємо те, що є (від 7 днів); інакше None. Порожні «дні до підключення» — не нулі."""
    day = 86_400
    if not history:
        return None
    first = min(r.time for r in history)
    chunks = [[r for r in history if start_ts - (i + 1) * WINDOW_DAYS * day <= r.time < start_ts - i * WINDOW_DAYS * day]
              for i in range(3) if start_ts - (i + 1) * WINDOW_DAYS * day >= first - day]
    if chunks:
        return int(median(value(c) for c in chunks))
    days = (start_ts - first) / day
    return int(value([r for r in history if r.time < start_ts]) * WINDOW_DAYS / days) if days >= 7 else None


def baseline_spent(history: Sequence[TxRow], start_ts: int, target_kind: str, name: str,
                   category: str | None, tz: tzinfo) -> int:
    """Звичне за місяць перед стартом (лише за періоди, де є дані)."""
    return covered_monthly(history, start_ts, lambda rows: target_spent(rows, target_kind, name, category, tz)) or 0


def measure(track, after: Sequence[TxRow], tz: tzinfo, payment_names: Sequence[str] | None = None) -> tuple[int, str]:
    """(результат коп./міс, пояснення). Додатне — краще, ніж було; 0 або менше — не вийшло."""
    kind = track.target_kind
    if kind in SPENDING_TARGETS:
        spent = target_spent(after, kind, track.target_name, track.target_category, tz)
        return track.baseline - spent, f"{_uah(spent)} за 30 днів проти звичних ~{_uah(track.baseline)}"
    if kind == "payment":
        if payment_names is None:
            return 0, "платежу вже немає в списку регулярних"
        charged = any(r.amount < 0 and r.description in payment_names for r in after)
        return (0, "ще списується") if charged else (track.expected, "за місяць списань не було")
    saved = saved_amount(after)   # savings
    return saved - track.baseline, f"відкладено {_uah(saved)} проти {_uah(track.baseline)} місяцем раніше"
