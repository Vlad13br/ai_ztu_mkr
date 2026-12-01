from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.tracking import baseline_spent, measure, target_spent

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 10, 12, 12, tzinfo=KYIV)     # понеділок


def row(day, amount, category="Кафе й ресторани", desc="Aroma", mcc=5812):
    return TxRow(int((START + timedelta(days=day)).timestamp()), amount, category, desc, 0, mcc=mcc)


def track(kind, baseline=0, expected=0, name="", category=None):
    return NS(target_kind=kind, target_name=name, target_category=category, baseline=baseline, expected=expected)


def test_target_spent_kinds():
    rows = [row(0, -30_000), row(1, -10_000, desc="AROMA"), row(2, -5_000, desc="Lviv"),
            row(5, -50_000, "Покупки", "Rozetka", 5999), row(1, 10_000), row(3, -9_000, "Розстрочка", "X", 4829)]
    assert target_spent(rows, "category", "Кафе й ресторани", "Кафе й ресторани", KYIV) == 45_000
    assert target_spent(rows, "shop", "Aroma", "Кафе й ресторани", KYIV) == 40_000
    assert target_spent(rows, "small", "", None, KYIV) == 15_000                # p2p і поповнення не рахуємо
    assert target_spent(rows, "weekend", "", None, KYIV) == 50_000              # 17.10 — субота


def test_baseline_is_median_of_three_months():
    hist = [row(-10, -100_000), row(-40, -300_000), row(-70, -120_000),
            row(-89, 1_000_000, "Надходження", "Зарплата", 0)]           # дані покривають усі три місяці
    assert baseline_spent(hist, int(START.timestamp()), "category", "", "Кафе й ресторани", KYIV) == 120_000


def test_measure_spending_better_and_worse():
    t = track("category", baseline=120_000, name="Кафе й ресторани", category="Кафе й ресторани")
    result, note = measure(t, [row(3, -50_000)], KYIV)
    assert result == 70_000 and "500 грн за 30 днів проти звичних ~1 200 грн" == note
    assert measure(t, [row(3, -150_000)], KYIV)[0] == -30_000


def test_measure_payment_and_savings():
    sub = track("payment", expected=24_000)
    assert measure(sub, [row(5, -24_000, "Підписки", "NETFLIX.COM")], KYIV, ["Netflix", "NETFLIX.COM"]) == \
        (0, "ще списується")
    assert measure(sub, [], KYIV, ["Netflix"]) == (24_000, "за місяць списань не було")
    assert measure(sub, [], KYIV, None)[0] == 0
    saved = measure(track("savings", baseline=100_000), [row(2, -300_000, "Відкладено", "На банку")], KYIV)
    assert saved[0] == 200_000 and "відкладено 3 000 грн проти 1 000 грн" in saved[1]
