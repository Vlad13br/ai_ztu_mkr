from datetime import datetime
from zoneinfo import ZoneInfo

from budget_bot.budget import budget_snapshot
from budget_bot.db import repo
from budget_bot.db.models import Account, RecurringPayment, Transaction
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 10, 11, 10, 0, tzinfo=KYIV)


def ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, tzinfo=KYIV).timestamp())


def tx(id_, account, when, amount, desc, category, excluded=False):
    return Transaction(id=id_, account_id=account, time=when, amount=amount, operation_amount=amount,
                       currency_code=980, balance=0, mcc=0, original_mcc=0, hold=False, cashback=0,
                       commission=0, description=desc, counter_name=None, comment=None,
                       category=category, excluded=excluded, mark=None)


async def seed(s):
    u = await repo.get_or_create_user(s, 1)
    u.salary_pattern = "acme"
    u.savings_monthly, u.savings_usd = 200_000, 0   # план у гривнях
    await repo.upsert_accounts(s, 1, client_info())
    (await s.get(Account, "acc_usd")).tracked = True
    s.add_all([
        tx("sal", "acc_usd", ts(2026, 10, 6), 150_000, "Від: Acme LLC", "Надходження", True),
        tx("cafe", "acc_black", ts(2026, 10, 8), -60_000, "Кафе", "Кафе й ресторани"),
        tx("cafe2", "acc_black", ts(2026, 10, 11, 9), -10_000, "Кава", "Кафе й ресторани"),
        tx("jar", "acc_black", ts(2026, 10, 7), -50_000, "На банку", "Відкладено", True),
        tx("old", "acc_black", ts(2026, 9, 20), -999_000, "Старе", "Розваги"),
    ])
    s.add(RecurringPayment(user_id=1, description="Андрій", category="Розстрочка",
                           amount=772_000, day=17, confirmed=True))
    await s.commit()
    return u


async def test_snapshot_end_to_end(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    # black: 15 000 − 10 000 кредитного ліміту = 5 000 грн; usd: $100 × 40 = 4 000 грн
    assert snap.available == 500_000 + 400_000 and snap.usd_missing is False
    assert snap.period.start.isoformat() == "2026-10-06"
    assert snap.period.next_payday.isoformat() == "2026-11-06"
    assert snap.days_left == 26
    assert snap.upcoming == 772_000
    assert snap.saved == 50_000 and snap.savings_left == 150_000
    assert snap.spent_period == 70_000          # «Старе» з вересня не входить
    pool = 900_000 + 10_000 - 772_000                # мета відкласти не резервується
    assert snap.free_pool == pool and snap.per_day == pool // 26
    assert snap.left_today == max(0, pool // 26 - 10_000)   # 53 грн на день, кава 100 — сьогодні вже 0
    assert snap.forecast.run_out is not None


async def test_snapshot_without_usd_rate_flags_missing(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=None)
    assert snap.available == 500_000 and snap.usd_missing is True


async def test_snapshot_paid_recurring_not_upcoming(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        s.add(tx("andr", "acc_black", ts(2026, 10, 9), -772_000, "Андрій", "Розстрочка"))
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.upcoming == 0


def test_limit_history_window_is_90_days_before_period():
    from budget_bot.budget import limit_history_bounds
    assert limit_history_bounds(1_000_000_000) == (1_000_000_000 - 90 * 86_400, 1_000_000_000)


async def test_snapshot_forecast_counts_groceries(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        s.add(tx("food", "acc_black", ts(2026, 10, 9), -300_000, "Ашан", "Продукти"))
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.spent_period == 370_000


async def test_snapshot_income_mode_uses_entered_salary_not_balances(session_factory):
    from datetime import date
    async with session_factory() as s:
        u = await seed(s)
        s.add(tx("tax", "acc_black", ts(2026, 10, 9), -190_200, "ГУ ДПС", "Податки"))
        await repo.set_period_income(s, 1, date(2026, 10, 6), 100_000, 4_000_000)
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.income_usd == 100_000 and snap.income_uah == 4_000_000
    # податки не зменшують зарплату; покладене в банку (50 000) — уже не в руках, а план відкладання
    # за це зменшився (ще 150 000), тож відкладене не рахується ні вільним, ні двічі
    assert snap.available == 4_000_000 - 70_000 - 50_000
    assert snap.needs_income is False
    pool = snap.available + 10_000 - 772_000
    assert snap.per_day == pool // 26


async def test_snapshot_asks_for_income_when_salary_tracked(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.income_uah is None and snap.needs_income is True


async def test_snapshot_usd_savings_plan_converted_at_rate(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        u.savings_monthly, u.savings_usd = 0, 10_000
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.savings_usd == 10_000
    assert snap.savings_monthly == 400_000 and snap.savings_left == 400_000 - 50_000


async def test_new_user_defaults_to_100_usd_savings(session_factory):
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 42)
        await s.commit()
        assert u.savings_usd == 10_000


async def test_snapshot_exposes_free_pool(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.free_pool == snap.available + 10_000 - snap.upcoming   # накопичення — мета, не резерв


async def test_snapshot_cards_and_jars(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.jars_total == 200_000                 # «Відпустка» з factories
    assert snap.cards_total == 900_000                # банки не входять у картки
    assert snap.available == 900_000                  # і не входять у available


async def test_snapshot_usd_jar_converted_or_skipped(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        (await s.get(Account, "jar1")).currency_code = 840
        await s.commit()
        assert (await budget_snapshot(s, u, NOW, usd_rate=40.0)).jars_total == 8_000_000
        assert (await budget_snapshot(s, u, NOW, usd_rate=None)).jars_total == 0


async def test_snapshot_habit_pool_returns_all_of_todays_spending(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        s.add(tx("groc", "acc_black", ts(2026, 10, 11, 9), -30_000, "Сільпо", "Продукти"))
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    # кава (10 000) і продукти (30 000) сьогодні повертаються в пул
    pool = snap.available + 40_000 - snap.upcoming
    assert snap.habit.overshoot == snap.habit.projected - pool
    assert snap.habit.safe_per_day == snap.per_day


async def test_snapshot_alias_payment_counts_as_paid_and_fixed(session_factory):
    from sqlalchemy import select
    async with session_factory() as s:
        u = await seed(s)
        p = await s.scalar(select(RecurringPayment).where(RecurringPayment.description == "Андрій"))
        p.aliases = "Andrii L."
        s.add(tx("andr", "acc_black", ts(2026, 10, 10), -772_000, "Andrii L.", "Розстрочка"))
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.upcoming == 0
    assert snap.spent_period == 70_000          # розстрочка не в темпі


async def _rich_seed(s):
    u = await seed(s)
    s.add(tx("salary2", "acc_black", ts(2026, 10, 6, 13), 6_000_000, "Поповнення", "Надходження", True))
    await s.commit()
    (await s.get(Account, "acc_black")).balance = 7_500_000       # 65 000 власних
    await s.commit()
    return u


async def _history_seed(s):
    """Три місяці історії: продукти 500 грн щодня і взуття 3 000 раз на 30 днів."""
    from datetime import date, timedelta
    u = await _rich_seed(s)
    start = date(2026, 10, 6)
    for i in range(1, 95):
        d = start - timedelta(days=i)
        s.add(tx(f"food{i}", "acc_black", ts(d.year, d.month, d.day), -50_000, "Сільпо", "Продукти"))
    for i in range(3):
        d = start - timedelta(days=30 * i + 10)
        s.add(tx(f"shoes{i}", "acc_black", ts(d.year, d.month, d.day), -300_000, "Intertop", "Одяг і взуття"))
    await s.commit()
    return u


async def test_snapshot_no_big_envelope(session_factory):
    async with session_factory() as s:
        u = await _history_seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.per_day == snap.free_pool // snap.days_left
    assert snap.habit.habit_per_day <= 50_000       # звичний темп — лише щоденне, взуття (+100 грн/день) не входить


async def test_big_purchase_today_spreads_over_remaining_days(session_factory):
    async with session_factory() as s:
        u = await _history_seed(s)
        before = await budget_snapshot(s, u, NOW, usd_rate=40.0)
        s.add(tx("boots", "acc_black", ts(2026, 10, 11, 9), -200_000, "Intertop", "Одяг і взуття"))
        (await s.get(Account, "acc_black")).balance -= 200_000
        await s.commit()
        after = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert after.spent_today == before.spent_today                    # у щоденне сьогодні не йде
    assert after.free_pool == before.free_pool - 200_000
    assert after.per_day == (before.free_pool - 200_000) // after.days_left


async def test_groceries_today_reduce_today_limit(session_factory):
    async with session_factory() as s:
        u = await _history_seed(s)
        before = await budget_snapshot(s, u, NOW, usd_rate=40.0)
        s.add(tx("groc", "acc_black", ts(2026, 10, 11, 9), -40_000, "Сільпо", "Продукти"))
        (await s.get(Account, "acc_black")).balance -= 40_000
        await s.commit()
        after = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert after.spent_today == before.spent_today + 40_000
    assert after.per_day == before.per_day and after.left_today == before.left_today - 40_000


async def test_yesterday_spending_shows_limit_change(session_factory):
    async with session_factory() as s:
        u = await _history_seed(s)
        s.add(tx("dinner", "acc_black", ts(2026, 10, 10, 20), -300_000, "Ресторан", "Кафе й ресторани"))
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.yesterday_spent == 300_000
    assert snap.limit_delta == snap.per_day - (snap.free_pool + 300_000) // (snap.days_left + 1)
    assert snap.limit_delta < 0


async def test_period_limits_auto_and_manual(session_factory):
    from datetime import date
    from budget_bot.budget import period_limits
    async with session_factory() as s:
        await _history_seed(s)
        auto = await period_limits(s, 1, date(2026, 10, 6), KYIV)
        assert auto == {"Продукти": 1_500_000}                     # 30 днів × 500 грн; взуття — без ліміту
        await repo.set_limit(s, 1, "Продукти", 1_000_000)
        await repo.set_limit(s, 1, "Одяг і взуття", 100_000)       # на велике ручний ліміт не діє
        await s.commit()
        assert await period_limits(s, 1, date(2026, 10, 6), KYIV) == {"Продукти": 1_000_000}


async def test_period_limits_frozen_for_period(session_factory):
    from datetime import date
    from budget_bot.budget import period_limits
    async with session_factory() as s:
        await _history_seed(s)
        first = await period_limits(s, 1, date(2026, 10, 6), KYIV)
        # перекатегоризація старих покупок посеред періоду не зсуває вже порахований ліміт
        for t in (await s.scalars(__import__("sqlalchemy").select(Transaction))).all():
            t.category = "Розваги"
        await s.commit()
        assert await period_limits(s, 1, date(2026, 10, 6), KYIV) == first
        assert await period_limits(s, 1, date(2026, 11, 6), KYIV) != first    # нова зарплата — новий розрахунок


async def test_snapshot_upcoming_items_and_life_pool(session_factory):
    async with session_factory() as s:
        u = await seed(s)
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
        assert snap.upcoming_items == (("Андрій", 772_000),)
        assert snap.mandatory_period == 772_000 and snap.life_pool is None   # без /income — невідомо
        await repo.set_period_income(s, 1, snap.period.start, 107_500, 4_300_000)
        await s.commit()
        snap = await budget_snapshot(s, u, NOW, usd_rate=40.0)
    assert snap.life_pool == 4_300_000 - 772_000
