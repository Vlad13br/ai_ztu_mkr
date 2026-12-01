from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.habits import habit_forecast

KYIV = ZoneInfo("Europe/Kyiv")
TODAY = date(2026, 10, 12)          # понеділок
PAYDAY = date(2026, 10, 26)         # 14 днів: 10 буднів, 4 вихідні


def row(d: date, amount: int, category="Кафе й ресторани", desc="Кафе") -> TxRow:
    return TxRow(int(datetime(d.year, d.month, d.day, 12, tzinfo=KYIV).timestamp()), amount, category, desc, 0)


def history(weekday=-50_000, weekend=-150_000, days=90):
    rows = []
    for i in range(1, days + 1):
        d = TODAY - timedelta(days=i)
        rows.append(row(d, weekend if d.weekday() >= 5 else weekday))
    return rows


def run(hist, period=(), pool=1_000_000, pace=0, fixed=frozenset(), start=date(2026, 10, 6)):
    return habit_forecast(hist, list(period), set(fixed), TODAY, start, PAYDAY, pool, 70_000, pace, KYIV)


def test_weekdays_and_weekends_weighted():
    f = run(history())
    assert f.from_history
    assert f.projected == 10 * 50_000 + 4 * 150_000
    assert f.habit_per_day == f.projected // 14
    assert f.safe_per_day == 70_000


def test_overshoot_and_reserve():
    assert run(history(), pool=1_000_000).overshoot == 100_000
    f = run(history(), pool=1_500_000)
    assert f.overshoot == -400_000 and f.risky == ()


def test_one_off_purchase_ignored():
    hist = history() + [row(TODAY - timedelta(days=3), -5_000_000, "Покупки", "Ноутбук")]
    assert run(hist).projected == 10 * 50_000 + 4 * 150_000


def test_excluded_and_fixed_ignored():
    d = TODAY - timedelta(days=2)
    hist = history() + [row(d, -300_000, "Податки", "ЄП"), row(d, -40_000, "Розстрочка", "Андрій")]
    assert run(hist, fixed={"Андрій"}).projected == 10 * 50_000 + 4 * 150_000


def test_days_without_spending_count_as_zero():
    hist = [r for r in history() if datetime.fromtimestamp(r.time, KYIV).date().weekday() >= 5]
    assert run(hist).projected == 4 * 150_000


def test_refund_reduces_day():
    d = TODAY - timedelta(days=1)                  # субота
    base = run(history()).projected
    assert run(history() + [row(d, 26_000)]).projected < base


def test_little_history_uses_period_pace():
    f = run(history(days=10), pace=90_000)
    assert not f.from_history and f.projected == 90_000 * 14


def test_no_history_at_all():
    f = run([], pace=0)
    assert not f.from_history and f.projected == 0 and f.habit_per_day == 0


def test_risky_categories_over_norm():
    period = [row(date(2026, 10, d), -200_000, "Таксі й транспорт", "Uklon") for d in range(6, 13)]
    period += [row(date(2026, 10, 7), -100_000, "Кафе й ресторани")]
    f = run(history(), period=period, pool=0)
    assert f.overshoot > 0
    assert f.risky[0] == "Таксі й транспорт" and len(f.risky) <= 2


def test_one_off_in_period_not_risky():
    period = [row(date(2026, 10, 8), -5_000_000, "Покупки", "Ноутбук")]
    f = run(history(), period=period, pool=0)
    assert "Покупки" not in f.risky
    assert f.risky == ("Кафе й ресторани",)        # запасний варіант — найбільша норма


def test_planned_purchase_not_a_habit():
    d = TODAY - timedelta(days=2)
    planned = TxRow(row(d, 0).time, -200_000, "Одяг і взуття", "Intertop", 0, planned=True)
    assert run(history() + [planned]).projected == 10 * 50_000 + 4 * 150_000
