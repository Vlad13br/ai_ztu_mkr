"""Фінансова подушка: на скільки місяців необхідних витрат вистачить резерву в банках."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import is_excluded
from budget_bot.domain.groups import NEED, group_of

CUSHION_STEPS = (1, 3, 6)              # місяців необхідних витрат


@dataclass(frozen=True)
class Cushion:
    reserve: int
    monthly_need: int
    next_target: int | None   # None — 6 місяців уже є (або необхідних витрат не видно)
    next_months: int | None

    @property
    def months(self) -> float | None:
        return int(self.reserve * 10 / self.monthly_need) / 10 if self.monthly_need > 0 else None


def essential_monthly(months: Sequence[Sequence[TxRow]], overrides: Mapping[str, str],
                      value_recurring: int = 0) -> int | None:
    """Медіана «необхідного» за повні місяці (місяць без жодних даних не рахується) + регулярні з «важливого»."""
    totals = [max(0, -sum(r.amount for r in rows if not is_excluded(r.category) and not r.planned
                          and group_of(r.category, overrides) == NEED))
              for rows in months if rows]
    return int(median(totals)) + value_recurring if totals else None


def make_cushion(reserve: int, monthly_need: int | None) -> Cushion | None:
    if monthly_need is None:
        return None
    if monthly_need <= 0:
        return Cushion(reserve, 0, None, None)
    step = next((m for m in CUSHION_STEPS if reserve < m * monthly_need), None)
    return Cushion(reserve, monthly_need, step * monthly_need if step else None, step)
