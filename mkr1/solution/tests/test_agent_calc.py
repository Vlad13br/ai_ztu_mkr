from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from budget_bot.agent.calc import (Filter, breakdown, compare, purchases, resolve_period, spend_summary, top,
                                   what_if)
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import GROCERIES, TAXI, TRANSFERS

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=KYIV)


def ts(day, hour=0):
    return int((datetime(2026, 11, 1, hour, tzinfo=KYIV) + timedelta(days=day - 1)).timestamp())


def row(day, hour, amount_uah, category, desc, mcc=5411):
    return TxRow(time=ts(day, hour) + 720, amount=amount_uah * 100, category=category, description=desc,
                 cashback=0, mcc=mcc)


def test_breakdown_by_hour_finds_morning_taxi():
    rows = [row(d, 8, -200, TAXI, "Uklon") for d in range(3, 17)] + [row(d, 19, -150, TAXI, "Bolt") for d in (5, 9, 12, 15)]
    b = {x["група"]: x for x in breakdown(rows, ts(1), ts(31), "hour", Filter(category=TAXI), set(), KYIV)}
    assert b["до 9:00"]["покупок"] == 14 and b["до 9:00"]["грн"] == 2800 and b["до 9:00"]["частка_відсотків"] == 82


def test_what_if_half_of_morning_trips_by_bus():
    rows = [row(d, 8, -200, TAXI, "Uklon") for d in range(1, 31)]
    w = what_if(rows, ts(1), ts(31), Filter(category=TAXI), set(), KYIV, {"hour": "до 9:00"}, 0.5)
    assert w["покупок_у_бакеті"] == 30 and w["економія_за_період_грн"] == 3000 and w["економія_на_місяць_грн"] == 3000


def test_empty_period_says_no_data():
    assert spend_summary([], ts(1), ts(31), Filter(), set())["даних_немає"] is True


def test_purchases_hide_person_names():
    r = row(3, 12, -500, TRANSFERS, "Viktoriia S.", mcc=4829)
    p = purchases([r], ts(1), ts(31), Filter(), set(), KYIV, 20)[0]
    assert p["магазин"] == "переказ людині" and p["коли"] == "вт 03.11 12:12"


def test_fixed_payments_are_not_counted():
    r = row(5, 10, -2633, "Розстрочка", "Платіж RozetkaPay")
    assert spend_summary([r], ts(1), ts(31), Filter(), {"Платіж RozetkaPay"})["грн"] == 0


def test_refunds_ignored_and_summary():
    rows = [row(3, 9, -100, TAXI, "Uklon"), row(4, 9, -201, TAXI, "Uklon"), row(5, 9, 50, TAXI, "Uklon")]
    s = spend_summary(rows, ts(1), ts(31), Filter(), set())
    assert s == {"грн": 301, "покупок": 2, "середній_чек_грн": 150, "даних_немає": False}


def test_compare_and_top():
    a = [row(3, 9, -100, TAXI, "Uklon")]
    b = [row(10, 9, -150, TAXI, "Bolt")]
    c = compare(a + b, (ts(1), ts(8)), (ts(8), ts(15)), Filter(), set())
    assert c == {"a_грн": 100, "b_грн": 150, "різниця_грн": 50, "різниця_відсотків": 50}
    assert top(a + b, ts(1), ts(31), "shop", 1, Filter(), set())[0]["група"] == "Bolt"


def test_resolve_budget_month_and_calendar_month():
    s, e, _ = resolve_period("2026-10", NOW, date(2026, 11, 5), date(2026, 10, 6))
    assert datetime.fromtimestamp(s, KYIV).date() == date(2026, 10, 1)
    with pytest.raises(ValueError):
        resolve_period("next_year", NOW, date(2026, 11, 5), date(2026, 10, 6))


def test_resolve_weeks():
    s, e, _ = resolve_period("this_week", NOW, date(2026, 11, 5), date(2026, 10, 6))
    assert datetime.fromtimestamp(s, KYIV).date() == date(2026, 11, 16) and e == int(NOW.timestamp())
    s, e, _ = resolve_period("last_week", NOW, date(2026, 11, 5), date(2026, 10, 6))
    assert datetime.fromtimestamp(s, KYIV).date() == date(2026, 11, 9)


def _by(rows, by, flt=Filter()):
    return {x["група"]: x for x in breakdown(rows, ts(1), ts(31), by, flt, set(), KYIV)}


def _at(day, hour, minute, amount_kop, desc="Shop", cat=GROCERIES, mcc=5411):
    return TxRow(time=ts(day, hour) + minute * 60, amount=amount_kop, category=cat, description=desc,
                 cashback=0, mcc=mcc)


def test_hour_bucket_edges():
    rows = [_at(3, 8, 59, -10000), _at(3, 9, 0, -10000), _at(3, 11, 59, -10000), _at(3, 12, 0, -10000),
            _at(3, 16, 59, -10000), _at(3, 17, 0, -10000), _at(3, 21, 59, -10000), _at(3, 22, 0, -10000),
            _at(3, 23, 59, -10000), _at(4, 0, 0, -10000)]
    b = _by(rows, "hour")
    assert {k: v["покупок"] for k, v in b.items()} == {"до 9:00": 2, "9–12": 2, "12–17": 2, "17–22": 2,
                                                        "після 22:00": 2}
    assert list(b) == ["до 9:00", "9–12", "12–17", "17–22", "після 22:00"]


def test_amount_bucket_edges_and_weekday():
    rows = [_at(3, 10, 0, -9999), _at(3, 10, 0, -10000), _at(4, 10, 0, -29999), _at(5, 10, 0, -30000),
            _at(5, 10, 0, -99999), _at(5, 10, 0, -100000)]
    b = _by(rows, "amount")
    assert [(k, v["покупок"]) for k, v in b.items()] == [("до 100 грн", 1), ("100–300 грн", 2),
                                                          ("300–1000 грн", 2), ("від 1000 грн", 1)]
    w = _by(rows, "weekday")
    assert w["вт"]["покупок"] == 2 and w["ср"]["покупок"] == 1 and w["чт"]["покупок"] == 3
    assert list(w) == ["вт", "ср", "чт"]


def test_shop_filter_uses_shop_key_and_blocks_p2p_oracle():
    rows = [row(3, 9, -100, GROCERIES, "MAGAZYN GYRMAN"), row(4, 9, -50, GROCERIES, "MAHAZYN HURMAN"),
            row(5, 9, -70, GROCERIES, "Other Shop"), row(6, 9, -500, TRANSFERS, "Viktoriia S.", mcc=4829)]
    s = spend_summary(rows, ts(1), ts(31), Filter(shop="Magazyn Gyrman"), set())
    assert s["грн"] == 150 and s["покупок"] == 2
    assert spend_summary(rows, ts(1), ts(31), Filter(shop="Viktoriia"), set())["даних_немає"] is True
    assert spend_summary(rows, ts(1), ts(31), Filter(shop="переказ людині"), set())["грн"] == 500


def test_p2p_masked_in_breakdown_and_top():
    rows = [row(6, 9, -500, TRANSFERS, "Viktoriia S.", mcc=4829), row(7, 9, -300, TRANSFERS, "Oleh K.", mcc=4829),
            row(8, 9, -100, GROCERIES, "Silpo")]
    b = _by(rows, "shop")
    assert set(b) == {"переказ людині", "Silpo"} and b["переказ людині"]["грн"] == 800
    assert top(rows, ts(1), ts(31), "shop", 5, Filter(), set())[0]["група"] == "переказ людині"


def test_periods_rolling_and_budget():
    pay, prev = date(2026, 11, 5), date(2026, 10, 6)
    n = int(NOW.timestamp())
    assert resolve_period("last_30d", NOW, pay, prev)[:2] == (n - 30 * 86400, n)
    assert resolve_period("last_90d", NOW, pay, prev)[:2] == (n - 90 * 86400, n)
    s, e, _ = resolve_period("this_month", NOW, pay, prev)
    assert datetime.fromtimestamp(s, KYIV).date() == pay and e == n
    s, e, _ = resolve_period("last_month", NOW, pay, prev)
    assert datetime.fromtimestamp(s, KYIV).date() == prev and datetime.fromtimestamp(e, KYIV).date() == pay
    s, e, _ = resolve_period("2026-10", NOW, pay, prev)
    assert datetime.fromtimestamp(e, KYIV).date() == date(2026, 11, 1)
    s, e, _ = resolve_period("2026-12", NOW, pay, prev)
    assert datetime.fromtimestamp(e, KYIV).date() == date(2027, 1, 1)


def test_compare_with_zero_base():
    c = compare([row(10, 9, -150, TAXI, "Bolt")], (ts(1), ts(8)), (ts(8), ts(15)), Filter(), set())
    assert c["a_грн"] == 0 and c["різниця_відсотків"] == 0 and c["різниця_грн"] == 150


def test_what_if_cheaper_pct_weekday_and_scaling():
    rows = [row(d, 8, -200, TAXI, "Uklon") for d in (3, 10, 17)] + [row(4, 8, -200, TAXI, "Uklon")]
    f = Filter(category=TAXI)
    w = what_if(rows, ts(1), ts(31), f, set(), KYIV, {"weekday": "вт"}, 1.0, 50)
    assert w["покупок_у_бакеті"] == 3 and w["грн_у_бакеті"] == 600 and w["економія_за_період_грн"] == 300
    assert w["економія_на_місяць_грн"] == 300
    # період 15 днів: місяць = ×30/15
    w = what_if(rows, ts(1), ts(16), f, set(), KYIV, {"weekday": "вт"}, 1.0, 100)
    assert w["економія_за_період_грн"] == 400 and w["економія_на_місяць_грн"] == 800
    # clamp + порожній бакет = усі покупки
    w = what_if(rows, ts(1), ts(31), f, set(), KYIV, {}, 1.0, 250)
    assert w["покупок_у_бакеті"] == 4 and w["економія_за_період_грн"] == 800


def test_what_if_reports_period_days():
    rows = [row(d, 8, -200, TAXI, "Uklon") for d in range(1, 31)]
    assert what_if(rows, ts(1), ts(31), Filter(category=TAXI), set(), KYIV, {}, 0.5)["днів_у_періоді"] == 30
    assert what_if(rows, ts(1), ts(3), Filter(category=TAXI), set(), KYIV, {}, 0.5)["днів_у_періоді"] == 2
