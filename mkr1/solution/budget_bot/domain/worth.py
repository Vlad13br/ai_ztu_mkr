"""Оцінка покупок («варта своїх грошей?»): відповіді йдуть у розбори для AI."""
from collections.abc import Sequence

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import CATEGORIES, TRANSFERS, is_excluded, is_p2p

WORTH_MIN = 30_000       # 300 грн — дрібніші необовʼязкові не питаємо
ASK_AFTER_DAYS = 3       # оцінка має сенс, коли покупка вже «відлежалась»
ASK_WITHIN_DAYS = 7
MAX_PER_DAY = 2


def worth_candidates(rows: Sequence[TxRow], asked: set[str], now_ts: int,
                     fixed: set[str] = frozenset()) -> list[TxRow]:
    """Покупки 3–7 днів тому: необовʼязкові від 300 грн або позначені імпульсом; найдорожчі першими."""
    oldest, newest = now_ts - ASK_WITHIN_DAYS * 86_400, now_ts - ASK_AFTER_DAYS * 86_400
    found = [r for r in rows
             if oldest <= r.time <= newest and r.amount < 0 and r.worth is None and r.id not in asked
             and not is_excluded(r.category) and r.category != TRANSFERS and not is_p2p(r.mcc)
             and r.description not in fixed
             and ((CATEGORIES.get(r.category) == "discretionary" and -r.amount >= WORTH_MIN)
                  or r.intent == "impulse")]
    return sorted(found, key=lambda r: r.amount)[:MAX_PER_DAY]
