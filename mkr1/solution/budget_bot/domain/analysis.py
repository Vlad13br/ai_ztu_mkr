"""Місячний аналіз: факти за минулий бюджетний місяць, усі цифри пораховані тут."""
from collections.abc import Sequence
from datetime import date, datetime, timedelta, tzinfo

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.categories import TRANSFERS, is_excluded, is_p2p
from budget_bot.domain.forecast import budget_spent, pay_period, salary_paydays, saved_amount
from budget_bot.domain.limits import limit_spent
from budget_bot.domain.review import build_weekly, weekly_facts

FALLBACK_DAYS = 30


def previous_period(today: date, salary_dates: Sequence[date], fallback_day: int) -> tuple[date, date]:
    """Останній завершений бюджетний місяць: між двома останніми зарплатами (кінець не включно)."""
    paydays = [d for d in salary_paydays(salary_dates) if d <= today]
    if len(paydays) >= 2:
        return paydays[-2], paydays[-1]
    end = pay_period(today, salary_dates, fallback_day).start
    start = pay_period(end - timedelta(days=1), salary_dates, fallback_day).start   # справжній початок, не «30 днів»
    return (start if start < end else end - timedelta(days=FALLBACK_DAYS)), end


def build_month_analysis(rows: Sequence[TxRow], history: Sequence[TxRow], limits: dict[str, int],
                         history_months: float, period: tuple[date, date], income_uah: int | None,
                         savings_target: int, goals: tuple[int, int], tz: tzinfo,
                         fixed: set[str] = frozenset(), answered: int | None = None) -> dict:
    """fixed — описи підтверджених регулярних платежів: у звичках (дні, магазини) їх не рахуємо.
    answered — скільки разів відповідали «заплановано?»; 0 → про імпульси мовчимо (даних немає)."""
    spent = budget_spent(rows)
    by_cat, before = spent_by_category(rows), spent_by_category(history)
    on_limit = limit_spent(rows)   # проти лімітів — лише щоденне, як у /limit
    saved = saved_amount(rows)
    habit_rows = [r for r in rows if r.description not in fixed]
    habits = weekly_facts(build_weekly(habit_rows, [], habit_rows, {}, 1.0, tz=tz))

    cats = []
    for c, v in sorted(by_cat.items(), key=lambda kv: -kv[1])[:8]:
        if v <= 0:
            continue
        avg = int(before.get(c, 0) / history_months) if history_months >= 1 else 0
        cats.append({"категорія": c, "грн": v // 100, "середнє_грн": avg // 100,
                     "зміна_відсотків": round((v - avg) * 100 / avg) if avg else None})
    biggest = sorted((r for r in rows if r.amount < 0 and not is_excluded(r.category) and r.category != TRANSFERS
                      and not is_p2p(r.mcc)), key=lambda r: r.amount)[:3]
    impulses = [r for r in rows if r.intent == "impulse" and r.amount < 0]
    facts = {
        "період": f"{period[0]:%d.%m}–{period[1] - timedelta(days=1):%d.%m}",
        "днів": (period[1] - period[0]).days,
        "витрачено_грн": spent // 100,
        "зарплата_грн": income_uah // 100 if income_uah else None,
        "залишилось_із_зарплати_грн": (income_uah - spent - saved) // 100 if income_uah else None,   # як в /overview
        "відкладено_грн": saved // 100,
        "план_відкладання_грн": savings_target // 100,
        "план_відкладання_виконано": saved >= savings_target if savings_target else None,
        "ліміти": [{"категорія": c, "ліміт_грн": lim // 100, "витрачено_грн": max(0, on_limit.get(c, 0)) // 100,
                    "дотримано": on_limit.get(c, 0) <= lim, "різниця_грн": (on_limit.get(c, 0) - lim) // 100}
                   for c, lim in limits.items()],
        "категорії_проти_середнього": cats,
        "найбільші_покупки": [{"магазин": r.description, "грн": -r.amount // 100,
                               "дата": f"{datetime.fromtimestamp(r.time, tz):%d.%m}"} for r in biggest],
        "тижневі_цілі": {"поставлено": goals[0], "виконано": goals[1]},
    }
    if answered is None:
        answered = sum(1 for r in rows if r.intent)
    if answered:
        facts["відповідей_заплановано"] = answered
        facts["імпульсних_покупок"] = len(impulses)
        facts["імпульсних_грн"] = -sum(r.amount for r in impulses) // 100
    regretted = [r for r in rows if r.worth == "no" and r.amount < 0]   # 👎 «не варта своїх грошей»
    if regretted:
        facts["пошкодував_покупок"] = len(regretted)
        facts["пошкодував_грн"] = -sum(r.amount for r in regretted) // 100
    keys = ("топ_магазинів", "по_днях_тижня_грн", "найдорожчий_день") + (("імпульсні_магазини",) if answered else ())
    for key in keys:
        if key in habits:
            facts[key] = habits[key]
    return facts
