"""Групи витрат: необхідне / важливе для тебе; «зайве» — покупки, які ти сам оцінив як не варті."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import (
    CATEGORY_NAMES, FUEL, GROCERIES, HEALTH, HOME, INSTALLMENT, TAXI, UTILITIES, is_excluded,
)

NEED, VALUE = "need", "value"
DEFAULT_NEED = frozenset({GROCERIES, UTILITIES, INSTALLMENT, HEALTH, TAXI, FUEL, HOME})
GROUP_LABELS = {NEED: "🧱 Необхідне", VALUE: "💚 Важливе"}
GROUPABLE = [c for c in CATEGORY_NAMES if not is_excluded(c)]


def default_group(category: str) -> str:
    return NEED if category in DEFAULT_NEED else VALUE


def group_of(category: str, overrides: Mapping[str, str]) -> str:
    group = overrides.get(category)
    return group if group in (NEED, VALUE) else default_group(category)


@dataclass(frozen=True)
class GroupSplit:
    need: int
    value: int
    excess: int   # покупки з оцінкою «не варта» — винесені зі своєї групи


def group_split(rows: Sequence[TxRow], overrides: Mapping[str, str]) -> GroupSplit:
    totals = {NEED: 0, VALUE: 0, "excess": 0}
    for r in rows:
        if is_excluded(r.category):
            continue
        key = "excess" if r.worth == "no" and r.amount < 0 else group_of(r.category, overrides)
        totals[key] -= r.amount
    return GroupSplit(max(0, totals[NEED]), max(0, totals[VALUE]), max(0, totals["excess"]))
