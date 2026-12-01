from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from sqlalchemy.ext.asyncio import AsyncSession

from budget_bot.db import repo
from budget_bot.db.models import User
from budget_bot.domain.forecast import (
    Forecast, PayPeriod, available_funds, days_left, daily_spent,
    budget_spent, forecast, pay_period, saved_amount, variable_spent,
)
from budget_bot.domain.categories import is_excluded
from budget_bot.domain.habits import HABIT_WINDOW_DAYS, HabitForecast, habit_forecast
from budget_bot.domain.limits import auto_limits, limit_spent, merge_limits, monthly_blocks
from budget_bot.domain.recurring import PAID_EARLY_DAYS, upcoming_items


@dataclass(frozen=True)
class BudgetSnapshot:
    today: date
    period: PayPeriod
    days_left: int
    available: int
    usd_missing: bool
    upcoming: int
    savings_monthly: int
    saved: int
    savings_left: int
    per_day: int
    left_today: int
    spent_period: int  # нефіксовані витрати періоду — основа темпу прогнозу
    forecast: Forecast
    income_usd: int | None = None   # введена зарплата (/income), центи
    income_uah: int | None = None
    needs_income: bool = False      # зарплату видно, але суму ще не ввели
    savings_usd: int = 0            # план відкладання в $ (центи), якщо задано в доларах
    free_pool: int = 0              # гроші до зарплати без обовʼязкових (до ділення на дні), з поверненими сьогоднішніми щоденними
    spent_today: int = 0            # щоденні витрати сьогодні (без великих)
    cards_total: int = 0            # реальні гроші на відстежуваних картках ($ за курсом)
    jars_total: int = 0             # банки — відкладене, у бюджет не входить
    habit: HabitForecast | None = None
    yesterday_spent: int | None = None  # щоденні вчора (None — вчора був інший період)
    limit_delta: int = 0            # як учорашні щоденні змінили ліміт на день
    upcoming_items: tuple[tuple[str, int], ...] = ()  # з чого складається upcoming: (назва, сума)
    mandatory_period: int = 0       # обовʼязкові періоду: сплачені регулярні + ще не сплачені — основа «грошей на життя»

    @property
    def life_pool(self) -> int | None:
        """Гроші на життя за період: введена зарплата − усі обовʼязкові; None — зарплату не введено."""
        return None if self.income_uah is None else self.income_uah - self.mandatory_period


def _day_start(d: date, tz: tzinfo) -> int:
    return int(datetime.combine(d, time.min, tz).timestamp())


LIMIT_HISTORY_DAYS = 90


def limit_history_bounds(period_start_ts: int) -> tuple[int, int]:
    """Вікно для автолімітів: рівно 3 місяці до початку періоду."""
    return period_start_ts - LIMIT_HISTORY_DAYS * 86_400, period_start_ts


def period_bounds(period: PayPeriod, tz: tzinfo) -> tuple[int, int]:
    return _day_start(period.start, tz), _day_start(period.next_payday, tz)


async def period_limits(session: AsyncSession, user_id: int, period_start: date, tz: tzinfo) -> dict[str, int]:
    """Ліміти періоду: автоматичні (звичний рівень за 3 місяці) і ручні поверх них.
    Автоматичні рахуються раз на період і зберігаються — до зарплати не «пливуть» від нової формули
    чи перекатегоризації старих покупок."""
    auto = await repo.period_limit_set(session, user_id, period_start)
    if auto is None:
        history = await repo.tx_rows(session, user_id, *limit_history_bounds(_day_start(period_start, tz)))
        auto = auto_limits(monthly_blocks(history, period_start, tz, limit_spent))
        auto = await repo.save_period_limit_set(session, user_id, period_start, auto)
        await session.commit()   # читачі (/limit, графік) самі не комітять — інакше рахували б щоразу заново
    return merge_limits(auto, await repo.limits_for(session, user_id))


async def budget_snapshot(session: AsyncSession, user: User, now: datetime,
                          usd_rate: float | None) -> BudgetSnapshot:
    tz = now.tzinfo
    today = now.date()
    period = pay_period(today, await repo.salary_dates(session, user, tz), user.payday)
    cards = await repo.tracked_accounts(session, user.id)
    available, usd_missing = available_funds(
        [(a.balance, a.credit_limit, a.currency_code) for a in cards], usd_rate)
    cards_total = available
    jars_total, _ = available_funds(
        [(j.balance, 0, j.currency_code) for j in await repo.jar_accounts(session, user.id)], usd_rate)

    start_ts, _ = period_bounds(period, tz)
    rows = await repo.tx_rows(session, user.id, start_ts, int(now.timestamp()) + 1)
    income = await repo.period_income(session, user.id, period.start)
    if income is not None:
        # режим «моя зарплата»: введена сума мінус витрачене й уже покладене в банки (воно не в руках)
        available, usd_missing = income.amount_uah - budget_spent(rows) - saved_amount(rows), False
    needs_income = income is None and bool(user.salary_pattern)
    today_ts = _day_start(today, tz)

    saved = saved_amount(rows)
    savings_target = user.savings_monthly
    if user.savings_usd:
        savings_target = round(user.savings_usd * usd_rate) if usd_rate else 0
        usd_missing = usd_missing or not usd_rate
    savings_left = max(0, savings_target - saved)
    # оплати — з запасом до початку періоду: платіж, зроблений за кілька днів до зарплати, закриває свій строк
    pay_rows = await repo.tx_rows(session, user.id, start_ts - (PAID_EARLY_DAYS + 1) * 86_400,
                                  int(now.timestamp()) + 1)
    paid: dict[str, list[tuple[date, int]]] = {}
    for r in pay_rows:
        if r.amount < 0:
            paid.setdefault(r.description, []).append((datetime.fromtimestamp(r.time, tz).date(), -r.amount))
    fixed = await repo.confirmed_recurring(session, user.id)
    # оплата під будь-якою з назв платежу закриває його строк
    paid_by = {p.description: [x for n in p.names() for x in paid.get(n, ())] for p in fixed}
    items = upcoming_items(fixed, paid_by, today, period.next_payday, period.start)
    upcoming = sum(a for _, a in items)
    fixed_desc = {n for p in fixed for n in p.names()}
    spent = variable_spent(rows, fixed_desc)
    # обовʼязкові періоду = ще не сплачені + уже сплачені регулярні: так «на життя − витрачено» = залишок − обовʼязкові
    mandatory_period = upcoming - sum(r.amount for r in rows if not is_excluded(r.category) and r.description in fixed_desc)
    daily_today = daily_spent([r for r in rows if r.time >= today_ts], fixed_desc)

    left = days_left(today, period.next_payday)
    # $100 — мета, а не резерв: у ліміт на день не закладається; велика покупка просто зменшує залишок
    free_pool = available + daily_today - upcoming
    fc = forecast(today, period.start, period.next_payday, available, spent, upcoming, 0)
    per_day = max(0, free_pool // left)
    left_today = max(0, per_day - daily_today)
    history = await repo.tx_rows(session, user.id, _day_start(today - timedelta(days=HABIT_WINDOW_DAYS), tz), today_ts)
    elapsed = max(1, (today - period.start).days + 1)
    daily_pace = max(0, daily_spent(rows, fixed_desc)) // elapsed   # щоденний темп періоду — запасний, коли історії мало

    yesterday = today - timedelta(days=1)
    yesterday_spent, limit_delta = None, 0
    if yesterday >= period.start:
        yesterday_spent = daily_spent([r for r in rows if _day_start(yesterday, tz) <= r.time < today_ts], fixed_desc)
        # учора ліміт був ~(щоденне сьогодні + вчорашні) ÷ (днів + 1); різниця — ефект учорашнього дня
        limit_delta = per_day - max(0, (free_pool + yesterday_spent) // (left + 1))

    habit = habit_forecast(history, rows, fixed_desc, today, period.start, period.next_payday,
                           free_pool, per_day, daily_pace, tz)
    return BudgetSnapshot(today, period, left, available, usd_missing, upcoming, savings_target,
                          saved, savings_left, per_day, left_today, spent, fc,
                          income.amount_usd if income else None, income.amount_uah if income else None,
                          needs_income, user.savings_usd, free_pool, daily_today,
                          cards_total=cards_total, jars_total=jars_total, habit=habit,
                          yesterday_spent=yesterday_spent, limit_delta=limit_delta,
                          upcoming_items=tuple(items), mandatory_period=mandatory_period)
