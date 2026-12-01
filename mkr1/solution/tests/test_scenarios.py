"""Перевірка крайових сценаріїв бюджету: кожен тест порівнює «було» і «стало» для однієї події."""
from datetime import date

from sqlalchemy import select

from budget_bot.budget import budget_snapshot
from budget_bot.db import repo
from budget_bot.db.models import Account, RecurringPayment
from tests.test_budget import NOW, _rich_seed, seed, ts, tx

RATE = 40.0
PERIOD = date(2026, 10, 6)


async def _income_mode(s):
    await repo.set_period_income(s, 1, PERIOD, 120_000, 4_800_000)
    await s.commit()


async def _snap(s, u):
    return await budget_snapshot(s, u, NOW, usd_rate=RATE)


def same_budget(a, b):
    assert (a.available, a.free_pool, a.per_day, a.left_today, a.spent_period) == \
           (b.available, b.free_pool, b.per_day, b.left_today, b.spent_period)


# 1. Переказ між власними рахунками
async def test_own_transfer_does_not_change_budget(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        acc = await s.get(Account, "acc_usd")
        acc.currency_code, acc.balance = 980, 0               # друга гривнева картка, теж відстежується
        await s.commit()
        before = await _snap(s, u)
        s.add_all([tx("out", "acc_black", ts(2026, 10, 11, 9), -200_000, "На білу картку", "Між своїми рахунками", True),
                   tx("in", "acc_usd", ts(2026, 10, 11, 9), 200_000, "З чорної картки", "Між своїми рахунками", True)])
        (await s.get(Account, "acc_black")).balance -= 200_000
        acc.balance += 200_000
        await s.commit()
        same_budget(before, await _snap(s, u))
        await _income_mode(s)
        before_income = await _snap(s, u)
        s.add(tx("out2", "acc_black", ts(2026, 10, 11, 9, ), -100_000, "Переказ між власними рахунками",
                 "Між своїми рахунками", True))
        await s.commit()
        same_budget(before_income, await _snap(s, u))


# 2. Поповнення банки: гроші відкладені рівно один раз — і в режимі балансів, і в режимі /income
async def test_jar_topup_counts_once(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        for income_mode in (False, True):
            if income_mode:
                await _income_mode(s)
            before = await _snap(s, u)
            s.add(tx(f"jar{income_mode}", "acc_black", ts(2026, 10, 11, 9), -40_000, "На банку", "Відкладено", True))
            (await s.get(Account, "acc_black")).balance -= 40_000
            await s.commit()
            after = await _snap(s, u)
            assert after.saved == before.saved + 40_000
            assert after.savings_left == before.savings_left - 40_000
            # мета відкласти не резервується: гроші, покладені в банку, просто пішли з бюджету
            assert after.free_pool == before.free_pool - 40_000, f"income_mode={income_mode}"


# 3. Повернення за покупку: купив і повернули — бюджет як без покупки
async def test_refund_restores_budget(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        for income_mode in (False, True):
            if income_mode:
                await _income_mode(s)
            before = await _snap(s, u)
            k = int(income_mode)
            s.add_all([tx(f"buy{k}", "acc_black", ts(2026, 10, 8), -100_000, "Intertop", "Одяг і взуття"),
                       tx(f"ref{k}", "acc_black", ts(2026, 10, 11, 9), 100_000, "Intertop", "Одяг і взуття")])
            await s.commit()
            same_budget(before, await _snap(s, u))


async def test_refund_of_old_purchase_is_spread_not_dumped_on_today(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        s.add(tx("buy", "acc_black", ts(2026, 10, 8), -260_000, "Intertop", "Одяг і взуття"))
        (await s.get(Account, "acc_black")).balance -= 260_000
        await s.commit()
        before = await _snap(s, u)
        s.add(tx("ref", "acc_black", ts(2026, 10, 11, 9), 260_000, "Intertop", "Одяг і взуття"))
        (await s.get(Account, "acc_black")).balance += 260_000
        await s.commit()
        after = await _snap(s, u)
    assert after.per_day - before.per_day == 260_000 // after.days_left   # повернення ділиться на всі дні
    assert after.left_today - after.per_day == before.left_today - before.per_day


# 4. Зарплата в USD, витрати в UAH: конвертація не змінює бюджет
async def test_usd_conversion_keeps_budget(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        before = await _snap(s, u)
        s.add_all([tx("sell", "acc_usd", ts(2026, 10, 11, 9), -5_000, "Переказ між власними рахунками",
                      "Між своїми рахунками", True),
                   tx("buyuah", "acc_black", ts(2026, 10, 11, 9), 200_000, "З доларового рахунку",
                      "Між своїми рахунками", True)])
        (await s.get(Account, "acc_usd")).balance -= 5_000              # $50
        (await s.get(Account, "acc_black")).balance += 200_000          # 2 000 грн за курсом 40
        await s.commit()
        same_budget(before, await _snap(s, u))


# 5. Банк перейменував регулярний платіж: оплата під новою назвою — не дубль
async def test_renamed_recurring_payment_not_counted_twice(session_factory):
    from budget_bot.ingest import ingest_item
    from tests.factories import make_item
    async with session_factory() as s:
        u = await _rich_seed(s)
        before = await _snap(s, u)
        assert before.upcoming == 772_000
        account = await s.get(Account, "acc_black")
        await repo.add_rule(s, 1, "description", "andrii l", "Розстрочка")
        item = make_item(id="renamed", time=ts(2026, 10, 15), description="Andrii L.", mcc=4829, originalMcc=4829,
                         amount=-772_000, operationAmount=-772_000)
        await ingest_item(s, account, item)
        await s.commit()
        p = await s.scalar(select(RecurringPayment).where(RecurringPayment.description == "Андрій"))
        assert "Andrii L." in p.names()                                # назву підхоплено автоматично
        later = await budget_snapshot(s, u, NOW.replace(day=16), usd_rate=RATE)
    assert later.upcoming == 0                                         # платіж закрито
    assert later.spent_period == before.spent_period                   # і не в нефіксованих витратах


async def test_similar_amount_other_category_is_not_alias(session_factory):
    from budget_bot.ingest import ingest_item
    from tests.factories import make_item
    async with session_factory() as s:
        await _rich_seed(s)
        account = await s.get(Account, "acc_black")
        await ingest_item(s, account, make_item(id="tv", time=ts(2026, 10, 15), description="Comfy", mcc=5732,
                                                originalMcc=5732, amount=-772_000, operationAmount=-772_000))
        await s.commit()
        p = await s.scalar(select(RecurringPayment).where(RecurringPayment.description == "Андрій"))
        assert p.names() == ["Андрій"]


# 7. Зарплата прийшла раніше: попередній період не ламається, новий — з нової дати
async def test_salary_date_shift_keeps_previous_period(session_factory):
    from budget_bot.domain.analysis import previous_period
    async with session_factory() as s:
        u = await seed(s)
        s.add(tx("sal2", "acc_usd", ts(2026, 11, 3), 150_000, "Від: Acme LLC", "Надходження", True))
        await s.commit()
        dates = [date(2026, 10, 6), date(2026, 11, 3)]
        assert previous_period(date(2026, 11, 4), dates, u.payday) == (date(2026, 10, 6), date(2026, 11, 3))
        await repo.set_period_income(s, 1, PERIOD, 120_000, 4_800_000)
        await s.commit()
        old = await budget_snapshot(s, u, NOW, usd_rate=RATE)                      # жовтень — як і був
    assert old.period.start == PERIOD and old.income_uah == 4_800_000


# 9. Банки не є одночасно вільними грошима і резервом
async def test_jars_never_count_as_free_money(session_factory):
    async with session_factory() as s:
        u = await _rich_seed(s)
        before = await _snap(s, u)
        (await s.get(Account, "jar1")).balance += 5_000_000
        await s.commit()
        after = await _snap(s, u)
    assert after.jars_total == before.jars_total + 5_000_000
    assert (after.available, after.free_pool, after.per_day) == (before.available, before.free_pool, before.per_day)
