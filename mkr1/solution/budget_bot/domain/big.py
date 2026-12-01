"""Великі й разові витрати: у щоденну цифру сьогодні не йдуть — зменшують залишок і діляться на решту днів."""
from collections.abc import Sequence

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import (
    CARE, CASH, CLOTHES, GIFTS, HEALTH, HOME, INSTALLMENT, OTHER, SHOPPING, SPORT, TRANSFERS, TRAVEL, UTILITIES,
    is_excluded,
)

# догляд (стрижка, салон) — раз на кілька тижнів, а не щодня
BIG_CATEGORIES = frozenset({CARE, CLOTHES, HOME, HEALTH, SHOPPING, TRAVEL, GIFTS, SPORT, UTILITIES, INSTALLMENT})
BIG_IF_LARGE = frozenset({TRANSFERS, OTHER, CASH})   # дрібний переказ чи «Інше» — щоденне, великий — разове
LARGE_PAYMENT = 100_000     # 1 000 грн


def is_big(category: str, amount: int) -> bool:
    """amount зі знаком: повернення за велику покупку теж іде в кошик великих."""
    return category in BIG_CATEGORIES or (category in BIG_IF_LARGE and abs(amount) >= LARGE_PAYMENT)


def counted(rows: Sequence[TxRow], fixed: set[str]) -> list[TxRow]:
    """Витрати, що рахуються в бюджет: без виключених, підтверджених регулярних і запланованих."""
    return [r for r in rows if not is_excluded(r.category) and r.description not in fixed and not r.planned]
