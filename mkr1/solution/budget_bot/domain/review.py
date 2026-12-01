from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, tzinfo

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.categories import TRANSFERS, is_excluded, is_p2p
from budget_bot.domain.limits import limit_spent

SMALL = 20_000          # до 200 грн — «дрібна» покупка
LEAK_MIN_COUNT = 4
LEAK_PACE_GAP = 0.1


@dataclass(frozen=True)
class LimitStatus:
    category: str
    spent: int
    limit: int
    share: float


@dataclass(frozen=True)
class Leak:
    kind: str   # "shop" | "category"
    name: str
    amount: int
    count: int


@dataclass(frozen=True)
class WeeklyReview:
    spent: int
    prev_spent: int
    limits: list[LimitStatus]
    period_progress: float
    answered: int
    impulses: int
    impulse_amount: int
    leak: Leak | None
    top_categories: list[tuple[str, int]]
    top_merchants: list[tuple[str, int, int]] = field(default_factory=list)   # (магазин, коп., покупок)
    weekdays: list[int] = field(default_factory=list)                        # коп. по пн..нд
    impulse_shops: list[tuple[str, int, int]] = field(default_factory=list)  # (магазин, покупок, коп.)
    by_category: dict[str, int] = field(default_factory=dict)                # усі категорії за тиждень


def _total(rows: Sequence[TxRow]) -> int:
    return sum(v for v in spent_by_category(rows).values() if v > 0)


def build_weekly(week_rows: Sequence[TxRow], prev_week_rows: Sequence[TxRow], period_rows: Sequence[TxRow],
                 limits: dict[str, int], period_progress: float, tz: tzinfo | None = None) -> WeeklyReview:
    period_spent = limit_spent(period_rows)   # проти лімітів — лише щоденне, як у /limit
    statuses = [LimitStatus(c, max(0, period_spent.get(c, 0)), lim, max(0, period_spent.get(c, 0)) / lim)
                for c, lim in limits.items() if lim > 0]
    statuses.sort(key=lambda s: -s.share)

    answered = [r for r in week_rows if r.intent and r.amount < 0]
    impulses = [r for r in answered if r.intent == "impulse"]

    small: dict[str, list[int]] = defaultdict(list)
    for r in week_rows:
        if (r.amount < 0 and -r.amount <= SMALL and not is_excluded(r.category) and r.category != TRANSFERS
                and not is_p2p(r.mcc)):
            small[r.description].append(-r.amount)
    leak = None
    if small:
        name, amounts = max(small.items(), key=lambda kv: (len(kv[1]), sum(kv[1])))
        if len(amounts) >= LEAK_MIN_COUNT:
            leak = Leak("shop", name, sum(amounts), len(amounts))
    if leak is None:
        ahead = [s for s in statuses if s.share >= period_progress + LEAK_PACE_GAP]
        if ahead:
            worst = max(ahead, key=lambda s: s.share - period_progress)
            leak = Leak("category", worst.category, worst.spent, 0)

    week_by_cat = spent_by_category(week_rows)
    top = sorted(((c, v) for c, v in week_by_cat.items() if v > 0), key=lambda kv: -kv[1])[:3]
    shops: dict[str, list[int]] = defaultdict(list)
    for r in week_rows:
        if r.amount < 0 and not is_excluded(r.category) and r.category != TRANSFERS and not is_p2p(r.mcc):
            shops[r.description].append(-r.amount)
    merchants = sorted(((n, sum(a), len(a)) for n, a in shops.items()), key=lambda m: -m[1])[:5]
    weekdays = [0] * 7
    if tz is not None:
        for r in week_rows:
            if not is_excluded(r.category):
                weekdays[datetime.fromtimestamp(r.time, tz).weekday()] -= r.amount
    impulse: dict[str, list[int]] = defaultdict(list)
    for r in impulses:
        if not is_p2p(r.mcc) and r.category != TRANSFERS:
            impulse[r.description].append(-r.amount)
    impulse_shops = sorted(((n, len(a), sum(a)) for n, a in impulse.items()), key=lambda m: -m[2])[:3]
    return WeeklyReview(_total(week_rows), _total(prev_week_rows), statuses, period_progress,
                        len(answered), len(impulses), -sum(r.amount for r in impulses), leak, top,
                        merchants, weekdays if tz is not None else [], impulse_shops,
                        {c: v for c, v in week_by_cat.items() if v > 0})


def _limit_fact(s: LimitStatus, progress: float, days_left: int | None) -> dict:
    fact = {"категорія": s.category, "витрачено_грн": s.spent // 100, "ліміт_грн": s.limit // 100,
            "відсоток": round(s.share * 100), "випереджає_план": s.share >= progress + LEAK_PACE_GAP}
    if days_left:
        left = max(0, s.limit - s.spent)
        fact["лишилось_грн"] = left // 100
        fact["ціль_на_тиждень_грн"] = left * 7 // max(1, days_left) // 100
    return fact


def _leak_fact(leak: Leak) -> dict:
    fact = {"тип": "магазин" if leak.kind == "shop" else "категорія", "назва": leak.name,
            "сума_грн": leak.amount // 100, "покупок": leak.count}
    if leak.kind == "shop" and leak.count:
        fact.update({"середня_покупка_грн": leak.amount // leak.count // 100,
                     "покупок_якщо_вдвічі_рідше": leak.count // 2,
                     "економія_якщо_вдвічі_рідше_грн": leak.amount // 2 // 100})
    return fact


def weekly_facts(r: WeeklyReview, days_left: int | None = None) -> dict:
    """Факти для AI з уже порахованими цілями, щоб модель нічого не рахувала сама."""
    return {
        "витрачено_за_тиждень_грн": r.spent // 100,
        "тиждень_тому_грн": r.prev_spent // 100,
        "минуло_місяця_відсотків": round(r.period_progress * 100),
        "ліміти": [_limit_fact(s, r.period_progress, days_left) for s in r.limits],
        "відповідей_заплановано": r.answered,
        "імпульсних_покупок": r.impulses,
        "імпульсних_грн": r.impulse_amount // 100,
        "найбільша_протічка": None if r.leak is None else _leak_fact(r.leak),
        "топ_категорій": [{"категорія": c, "грн": v // 100} for c, v in r.top_categories],
        "топ_магазинів": [{"магазин": n, "грн": v // 100, "покупок": k} for n, v, k in r.top_merchants],
        "імпульсні_магазини": [{"магазин": n, "покупок": k, "грн": v // 100} for n, k, v in r.impulse_shops],
        **_weekday_facts(r.weekdays),
    }


WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


def _weekday_facts(weekdays: list[int]) -> dict:
    if not weekdays or not any(weekdays):
        return {}
    total = sum(max(0, v) for v in weekdays)
    best = max(range(7), key=lambda i: weekdays[i])
    return {"по_днях_тижня_грн": {d: max(0, v) // 100 for d, v in zip(WEEKDAYS, weekdays)},
            "найдорожчий_день": {"день": WEEKDAYS[best], "грн": weekdays[best] // 100,
                                 "частка_відсотків": round(weekdays[best] * 100 / total) if total else 0}}
