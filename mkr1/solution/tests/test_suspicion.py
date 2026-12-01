from datetime import datetime
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.suspicion import suspicion_signals

KYIV = ZoneInfo("Europe/Kyiv")


def at(day, hour, amount, desc="Ашан", category="Продукти", id_=None):
    ts = int(datetime(2026, 10, day, hour, tzinfo=KYIV).timestamp())
    return TxRow(time=ts, amount=amount, category=category, description=desc, cashback=0,
                 id=id_ or f"{desc}{day}{hour}{amount}")


def kinds(signals):
    return [s.kind for s in signals]


HISTORY = [at(d, 12, -50_000) for d in (1, 3, 5, 7)]


def test_big_purchase_at_known_shop():
    s = suspicion_signals(at(10, 12, -145_000), HISTORY, KYIV)
    assert kinds(s) == ["big"]
    assert "Ашан" in s[0].text and "500 грн" in s[0].text and "1 450 грн" in s[0].text


def test_normal_purchase_has_no_signals():
    assert suspicion_signals(at(10, 12, -60_000), HISTORY, KYIV) == []


def test_big_by_category_when_shop_is_rare():
    history = [at(d, 12, -40_000, desc=f"Shop{d}") for d in (1, 2, 3, 4, 5)]
    s = suspicion_signals(at(10, 12, -90_000, desc="Shop1"), history, KYIV)
    assert "big" in kinds(s) and "Продукти" in s[0].text


def test_no_big_signal_without_enough_history():
    assert "big" not in kinds(suspicion_signals(at(10, 12, -900_000), HISTORY[:2], KYIV))


def test_small_amount_never_big():
    history = [at(d, 12, -2_000) for d in (1, 3, 5)]
    assert "big" not in kinds(suspicion_signals(at(10, 12, -10_000), history, KYIV))


def test_third_grocery_trip_today():
    today = [at(10, 9, -20_000, "Гурман"), at(10, 11, -15_000, "АТБ")]
    s = suspicion_signals(at(10, 18, -30_000, "Гурман"), HISTORY + today, KYIV)
    assert "repeat" in kinds(s) and "3-я" in [x.text for x in s if x.kind == "repeat"][0]


def test_second_cafe_today():
    today = [at(10, 9, -10_000, "Кава", "Кафе й ресторани")]
    s = suspicion_signals(at(10, 14, -12_000, "McDonald’s", "Кафе й ресторани"), HISTORY + today, KYIV)
    assert "repeat" in kinds(s)


RICH = [TxRow(time=int(datetime(2026, 8, 1 + i % 28, 12, tzinfo=KYIV).timestamp()), amount=-50_000,
              category="Продукти", description="Ашан", cashback=0, id=f"rich{i}") for i in range(25)]


def test_new_shop_with_meaningful_amount():
    s = suspicion_signals(at(10, 12, -60_000, "Pinky", "Покупки"), RICH, KYIV)
    assert kinds(s) == ["new"] and "Pinky" in s[0].text


def test_new_shop_needs_rich_history():
    assert "new" not in kinds(suspicion_signals(at(10, 12, -60_000, "Pinky", "Покупки"), HISTORY, KYIV))


def test_new_shop_needs_history():
    assert suspicion_signals(at(10, 12, -60_000, "Pinky", "Покупки"), [], KYIV) == []


def test_night_only_for_discretionary():
    assert "night" in kinds(suspicion_signals(at(10, 23, -30_000, "Glovo", "Доставка їжі"), HISTORY, KYIV))
    assert "night" not in kinds(suspicion_signals(at(10, 23, -30_000), HISTORY, KYIV))


def test_limit_and_pace_signals():
    s = suspicion_signals(at(10, 12, -60_000), HISTORY, KYIV, limit=950_000, category_spent=800_000,
                          period_progress=0.5)
    assert "limit" in kinds(s) and "84%" in [x.text for x in s if x.kind == "limit"][0]
    s = suspicion_signals(at(10, 12, -60_000), HISTORY, KYIV, limit=950_000, category_spent=500_000,
                          period_progress=0.2)
    assert "pace" in kinds(s)


def test_never_ask_for_mandatory_fixed_refunds_and_excluded():
    for category in ("Податки", "Комуналка й звʼязок", "Розстрочка", "Перекази людям", "Між своїми рахунками"):
        assert suspicion_signals(at(10, 23, -900_000, "X", category), HISTORY, KYIV) == []
    assert suspicion_signals(at(10, 12, -145_000), HISTORY, KYIV, fixed={"Ашан"}) == []
    assert suspicion_signals(at(10, 12, 145_000), HISTORY, KYIV) == []


def test_current_tx_not_counted_in_its_own_history():
    tx = at(10, 12, -145_000)
    assert kinds(suspicion_signals(tx, HISTORY + [tx], KYIV)) == ["big"]


def test_p2p_transfer_in_other_category_is_never_asked():
    tx = TxRow(time=int(datetime(2026, 10, 10, 23, tzinfo=KYIV).timestamp()), amount=-900_000,
               category="Кафе й ресторани", description="Viktoriia S.", cashback=0, id="p2p", mcc=4829)
    assert suspicion_signals(tx, RICH, KYIV) == []


def test_limit_signals_ignore_small_purchases():
    s = suspicion_signals(at(10, 12, -2_000, "Кава", "Кафе й ресторани"), HISTORY, KYIV,
                          limit=200_000, category_spent=190_000, period_progress=0.5)
    assert s == []


def _min(day, hour, minute, amount, desc="Uklon", category="Таксі й транспорт"):
    ts = int(datetime(2026, 10, day, hour, minute, tzinfo=KYIV).timestamp())
    return TxRow(time=ts, amount=amount, category=category, description=desc, cashback=0, id=f"{desc}{hour}{minute}")


def test_small_follow_up_charge_is_part_of_the_same_purchase():
    # Uklon: поїздка, а за 17 хв — доплата 1 грн за простій. Це не друга поїздка — не питаємо зовсім
    trip = _min(10, 8, 23, -2_500)
    assert suspicion_signals(_min(10, 8, 40, -100), [trip], KYIV) == []


def test_follow_up_does_not_count_as_separate_trip():
    # поїздка + доплата вранці, увечері — друга поїздка, а не третя
    morning = [_min(10, 8, 23, -12_000), _min(10, 8, 40, -500)]
    s = suspicion_signals(_min(10, 19, 0, -13_000), morning, KYIV)
    assert [x.text for x in s if x.kind == "repeat"] == ["Уже 2-я покупка в «Таксі й транспорт» сьогодні"]


def test_real_second_purchase_still_asked():
    # та сама служба, але за годину й більше або на звичайну суму — окрема покупка
    assert "repeat" in kinds(suspicion_signals(_min(10, 9, 40, -100), [_min(10, 8, 23, -12_000)], KYIV))
    assert "repeat" in kinds(suspicion_signals(_min(10, 8, 40, -12_000), [_min(10, 8, 23, -12_000)], KYIV))
