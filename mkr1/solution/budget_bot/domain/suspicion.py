from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import (
    CATEGORIES, GROCERIES, INSTALLMENT, TAXES, TRANSFERS, UTILITIES, is_excluded, is_p2p,
)
from budget_bot.domain.money import fmt_uah

NO_ASK = {UTILITIES, TAXES, INSTALLMENT, TRANSFERS}
MIN_AMOUNT = 15_000        # 150 грн — дрібніше не вважаємо «великим» чи «новим»
BIG_FACTOR = 1.5
MIN_SHOP_HISTORY = 3
MIN_CATEGORY_HISTORY = 5
NIGHT_FROM, NIGHT_TO = 22, 5
LIMIT_WARN = 0.8
PACE_GAP = 0.25
NEW_SHOP_MIN_HISTORY = 20       # «новий магазин» має сенс лише на обжитій історії
NEW_SHOP_MIN_DAYS = 30
FOLLOW_UP_SECONDS = 3_600       # доплата за простій (Uklon) приходить окремо, за 10–20 хв після поїздки


def is_follow_up(tx: TxRow, past: Sequence[TxRow]) -> bool:
    """Дрібна доплата до щойно зробленої покупки там само (простій таксі, чайові) — частина тієї ж покупки."""
    return -tx.amount < MIN_AMOUNT and any(
        r.description == tx.description and 0 <= tx.time - r.time <= FOLLOW_UP_SECONDS and r.amount < tx.amount
        for r in past)


@dataclass(frozen=True)
class Signal:
    kind: str  # big / repeat / new / night / limit / pace
    text: str


def _uah(kop: int) -> str:
    return fmt_uah(kop - kop % 100)


def suspicion_signals(tx: TxRow, history: Sequence[TxRow], tz: tzinfo, fixed: set[str] = frozenset(),
                      limit: int | None = None, category_spent: int = 0,
                      period_progress: float = 0.0) -> list[Signal]:
    if (tx.amount >= 0 or is_excluded(tx.category) or tx.category in NO_ASK or is_p2p(tx.mcc)
            or tx.description in fixed):
        return []
    amount = -tx.amount
    when = datetime.fromtimestamp(tx.time, tz)
    past = [r for r in history
            if r.amount < 0 and r.id != tx.id and r.time < tx.time and not is_excluded(r.category)]
    if is_follow_up(tx, past):
        return []
    same_shop = [-r.amount for r in past if r.description == tx.description]
    same_cat = [-r.amount for r in past if r.category == tx.category]
    signals: list[Signal] = []

    typical, where = None, ""
    if len(same_shop) >= MIN_SHOP_HISTORY:
        typical, where = int(median(same_shop)), f"У «{tx.description}»"
    elif len(same_cat) >= MIN_CATEGORY_HISTORY:
        typical, where = int(median(same_cat)), f"У категорії «{tx.category}»"
    if typical and amount >= MIN_AMOUNT and amount >= typical * BIG_FACTOR:
        signals.append(Signal("big", f"{where} зазвичай ~{_uah(typical)}, а тут {_uah(amount)}"))

    today = [r for r in past
             if r.category == tx.category and datetime.fromtimestamp(r.time, tz).date() == when.date()
             and not is_follow_up(r, past)]
    if len(today) >= (2 if tx.category == GROCERIES else 1):
        signals.append(Signal("repeat", f"Уже {len(today) + 1}-я покупка в «{tx.category}» сьогодні"))

    rich_history = (len(past) >= NEW_SHOP_MIN_HISTORY
                    and tx.time - min(r.time for r in past) >= NEW_SHOP_MIN_DAYS * 86_400)
    if rich_history and not same_shop and amount >= MIN_AMOUNT:
        signals.append(Signal("new", f"Перша покупка в «{tx.description}» — {_uah(amount)}"))

    if CATEGORIES.get(tx.category) == "discretionary" and (when.hour >= NIGHT_FROM or when.hour < NIGHT_TO):
        signals.append(Signal("night", f"Покупка о {when:%H:%M}"))

    if limit and amount >= MIN_AMOUNT:
        share = category_spent / limit
        if share >= LIMIT_WARN:
            signals.append(Signal("limit", f"«{tx.category}» — вже {round(share * 100)}% ліміту"))
        elif share >= period_progress + PACE_GAP:
            signals.append(Signal("pace", f"«{tx.category}»: {round(share * 100)}% ліміту "
                                          f"за {round(period_progress * 100)}% місяця"))
    return signals
