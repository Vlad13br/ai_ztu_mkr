from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.anomalies import find_anomalies, shop_key

KYIV = ZoneInfo("Europe/Kyiv")
TODAY = date(2026, 10, 12)


def row(d: date, amount: int, category="Таксі й транспорт", desc="Uklon", mcc=4121, planned=False) -> TxRow:
    return TxRow(int(datetime(d.year, d.month, d.day, 12, tzinfo=KYIV).timestamp()), amount, category, desc, 0,
                 mcc=mcc, planned=planned)


def window(k: int, n: int, amount=-10_000, **kw) -> list[TxRow]:
    """n покупок у k-му 14-денному відрізку (0 — поточний, що закінчується сьогодні)."""
    return [row(TODAY - timedelta(days=14 * k + i), amount, **kw) for i in range(n)]


def covered() -> list[TxRow]:
    """Історія від початку 6-го базового відрізка (виключена категорія — лише як межа даних)."""
    return [row(TODAY - timedelta(days=97), 1_000_000, "Надходження", "Зарплата", 0)]


def base(n=6, **kw) -> list[TxRow]:
    return [r for k in range(1, 7) for r in window(k, n, **kw)]


def test_category_growth_detected():
    [a] = find_anomalies(covered() + base() + window(0, 10), TODAY, KYIV)
    assert (a.kind, a.name, a.usual, a.current, a.count) == ("category", "Таксі й транспорт", 60_000, 100_000, 10)
    assert a.extra == 40_000 and a.growth_pct == 67 and a.month_extra == 40_000 * 30 // 14
    assert a.top_shop == "Uklon"


def test_few_transactions_no_signal():
    assert find_anomalies(covered() + base() + window(0, 3, -40_000), TODAY, KYIV) == []


def test_rare_category_no_signal():
    rows = covered() + window(1, 6) + window(2, 6) + window(0, 10)
    assert find_anomalies(rows, TODAY, KYIV) == []


def test_median_ignores_spike_in_base():
    rows = covered() + base() + [row(TODAY - timedelta(days=42 + i), -10_000) for i in range(14)] * 2
    [a] = find_anomalies(rows + window(0, 10), TODAY, KYIV)
    assert a.usual == 60_000


def test_refund_reduces_current():
    rows = covered() + base() + window(0, 10) + [row(TODAY, 20_000)]
    assert find_anomalies(rows, TODAY, KYIV) == []


def test_little_history():
    rows = [r for k in (0, 1) for r in window(k, 10)]
    assert find_anomalies(rows, TODAY, KYIV) == []
    assert find_anomalies([], TODAY, KYIV) == []


def test_one_off_in_current_window_ignored():
    rows = covered() + base() + window(0, 6) + [row(TODAY, -900_000, "Таксі й транспорт", "Bolt")]
    assert find_anomalies(rows, TODAY, KYIV) == []


def test_shop_signal_only_when_category_normal():
    cafe = dict(category="Кафе й ресторани", mcc=5812)
    rows = (covered() + base(**cafe, desc="Aroma") + base(**cafe, desc="Lviv Croissants")
            + window(0, 10, **cafe, desc="Aroma") + window(0, 2, **cafe, desc="Lviv Croissants"))
    [a] = find_anomalies(rows, TODAY, KYIV)
    assert (a.kind, a.name, a.category, a.current, a.usual) == ("shop", "Aroma", "Кафе й ресторани", 100_000, 60_000)


def test_shop_names_merged():
    rows = (covered() + base(category="Продукти", desc="MAGAZYN GYRMAN", mcc=5411)
            + window(0, 5, category="Продукти", desc="MAGAZYN GYRMAN", mcc=5411)
            + window(0, 5, category="Продукти", desc="MAHAZYN HURMAN", mcc=5411)
            + [row(TODAY - timedelta(days=13), -10_000, "Продукти", "MAHAZYN HURMAN", 5411)])
    [a] = find_anomalies(rows, TODAY, KYIV)
    assert a.top_shop == "MAGAZYN GYRMAN" and a.current == 110_000


def test_shop_key():
    assert shop_key("MAGAZYN GYRMAN") == shop_key("MAHAZYN HURMAN") == "mhzn hrmn"
    assert shop_key("Сільпо") == shop_key("Silpo")
    assert shop_key("Uklon") != shop_key("Ukrposhta")
    assert shop_key("KFC") == "kfc"


def test_fixed_planned_transfers_ignored():
    fixed_rows = base(category="Розстрочка", desc="Андрій", mcc=4829) + window(0, 10, category="Розстрочка",
                                                                           desc="Андрій", mcc=4829)
    p2p = base(category="Інше", desc="Viktoriia S.", mcc=4829) + window(0, 10, category="Інше",
                                                                    desc="Viktoriia S.", mcc=4829)
    planned = base() + window(0, 4) + window(0, 6, planned=True)
    rows = covered() + fixed_rows + p2p + planned
    assert find_anomalies(rows, TODAY, KYIV, fixed={"Андрій"}) == []
