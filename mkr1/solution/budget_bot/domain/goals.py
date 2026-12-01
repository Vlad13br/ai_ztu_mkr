"""Пам'ять коуча: цілі на тиждень ставить код (з тих самих порахованих цифр), через тиждень — перевіряє."""
from collections.abc import Sequence
from dataclasses import dataclass

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.review import LEAK_PACE_GAP, SMALL, WeeklyReview


@dataclass(frozen=True)
class Goal:
    kind: str      # shop_visits — не більше N покупок у магазині; category_week — не більше суми за тиждень
    name: str
    target: int    # покупок або коп.
    baseline: int  # як було цього тижня


@dataclass(frozen=True)
class GoalResult:
    goal: Goal
    actual: int
    done: bool


def _uah(kop: int) -> str:
    return f"{kop // 100:,}".replace(",", " ") + " грн"


TINY_TARGET = 10_000  # < 100 грн на тиждень — це фактично «без цієї категорії»


def goal_text(g: Goal) -> str:
    if g.kind == "shop_visits":
        return f"не більше {g.target} покупок у «{g.name}» (було {g.baseline})"
    if g.target < TINY_TARGET:
        return f"«{g.name}»: цього тижня без витрат — ліміт майже вичерпано (було {_uah(g.baseline)})"
    return f"«{g.name}»: до {_uah(g.target)} за тиждень (було {_uah(g.baseline)})"


def result_text(r: GoalResult) -> str:
    actual = str(r.actual) if r.goal.kind == "shop_visits" else _uah(r.actual)
    return f"{goal_text(r.goal)} — вийшло {actual} {'✅' if r.done else '❌'}"


def propose_goals(review: WeeklyReview, days_left: int) -> list[Goal]:
    goals: list[Goal] = []
    if review.leak and review.leak.kind == "shop" and review.leak.count >= 2:
        goals.append(Goal("shop_visits", review.leak.name, max(1, review.leak.count // 2), review.leak.count))
    ahead = [s for s in review.limits if s.share >= review.period_progress + LEAK_PACE_GAP and s.spent < s.limit]
    if ahead and days_left:
        # найбільше відставання в гривнях, а не у відсотках: продукти важливіші за дрібну категорію
        worst = max(ahead, key=lambda s: s.spent - s.limit * review.period_progress)
        target = (worst.limit - worst.spent) * 7 // max(1, days_left)
        # «було» — за цей тиждень, а не за весь місяць
        goals.append(Goal("category_week", worst.category, target, review.by_category.get(worst.category, 0)))
    return goals


def evaluate_goals(goals: Sequence[Goal], rows: Sequence[TxRow]) -> list[GoalResult]:
    spent = spent_by_category(rows)
    results = []
    for g in goals:
        if g.kind == "shop_visits":   # ті самі дрібні покупки, з яких рахувалась ціль (велика закупка — не «похід»)
            actual = sum(1 for r in rows if r.amount < 0 and -r.amount <= SMALL and r.description == g.name)
        else:
            actual = max(0, spent.get(g.name, 0))
        results.append(GoalResult(g, actual, actual <= g.target))
    return results
