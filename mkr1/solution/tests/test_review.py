from datetime import datetime
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.review import build_weekly, weekly_facts

KYIV = ZoneInfo("Europe/Kyiv")


def r(amount, category="Продукти", desc="Ашан", intent=None, day=10, hour=12):
    ts = int(datetime(2026, 10, day, hour, tzinfo=KYIV).timestamp())
    return TxRow(time=ts, amount=amount, category=category, description=desc, cashback=0, intent=intent)


def test_weekly_totals_impulses_and_limits():
    week = [r(-50_000), r(-30_000, "Кафе й ресторани", "Кава", "impulse"), r(-20_000, intent="planned"),
            r(-99_000, "Між своїми рахунками", "На чорну"), r(10_000, "Кафе й ресторани", "Кава")]
    prev = [r(-200_000)]
    rev = build_weekly(week, prev, week, {"Продукти": 100_000, "Кафе й ресторани": 50_000}, 0.4)
    assert rev.spent == 90_000 and rev.prev_spent == 200_000
    assert (rev.answered, rev.impulses, rev.impulse_amount) == (2, 1, 30_000)
    shares = {l.category: round(l.share, 2) for l in rev.limits}
    assert shares == {"Продукти": 0.7, "Кафе й ресторани": 0.4}
    assert rev.top_categories[0] == ("Продукти", 70_000)


def test_leak_is_shop_with_many_small_purchases():
    week = [r(-15_000, desc="Гурман", day=d) for d in (5, 6, 7, 8, 9)] + [r(-90_000, desc="Ашан")]
    rev = build_weekly(week, [], week, {}, 0.5)
    assert rev.leak.kind == "shop" and rev.leak.name == "Гурман" and rev.leak.count == 5
    assert rev.leak.amount == 75_000


def test_leak_falls_back_to_category_ahead_of_pace():
    week = [r(-90_000, "Кафе й ресторани", "Кафе")]
    rev = build_weekly(week, [], week, {"Кафе й ресторани": 100_000}, 0.3)
    assert rev.leak.kind == "category" and rev.leak.name == "Кафе й ресторани"


def test_leak_ignores_transfers_to_people():
    week = [r(-10_000, "Перекази людям", "Viktoriia S.", day=d) for d in (5, 6, 7, 8, 9)]
    rev = build_weekly(week, [], week, {}, 0.5)
    assert rev.leak is None
    assert "Viktoriia" not in str(weekly_facts(rev))


def test_weekly_facts_are_plain_numbers():
    rev = build_weekly([r(-50_000)], [r(-40_000)], [r(-50_000)], {"Продукти": 100_000}, 0.5)
    facts = weekly_facts(rev)
    assert facts["витрачено_за_тиждень_грн"] == 500 and facts["тиждень_тому_грн"] == 400
    assert facts["ліміти"][0]["категорія"] == "Продукти"


def test_recategorized_p2p_transfer_never_reaches_ai_facts():
    # переказ Вікі користувач переніс у «Кафе» — опис усе одно ім'я
    rows = [TxRow(time=int(datetime(2026, 10, d, 12, tzinfo=KYIV).timestamp()), amount=-12_000,
                  category="Кафе й ресторани", description="Viktoriia S.", cashback=0, mcc=4829)
            for d in range(1, 11)]
    rev = build_weekly(rows, [], rows, {}, 0.5)
    assert "Viktoriia" not in str(weekly_facts(rev))


def test_weekly_facts_mark_limits_ahead_of_plan():
    rows = [r(-90_000, "Кафе й ресторани", "Кафе"), r(-10_000, "Розваги", "Кіно")]
    facts = weekly_facts(build_weekly(rows, [], rows, {"Кафе й ресторани": 100_000, "Розваги": 100_000}, 0.3))
    flags = {l["категорія"]: l["випереджає_план"] for l in facts["ліміти"]}
    assert flags == {"Кафе й ресторани": True, "Розваги": False}


def test_weekly_facts_precompute_targets_and_leak_savings():
    week = [r(-15_000, desc="Гурман", day=d) for d in (5, 6, 7, 8, 9)] + [r(-90_000, "Кафе й ресторани", "Кафе")]
    rev = build_weekly(week, [], week, {"Кафе й ресторани": 100_000, "Продукти": 950_000}, 0.3)
    facts = weekly_facts(rev, days_left=14)
    cafe = next(l for l in facts["ліміти"] if l["категорія"] == "Кафе й ресторани")
    assert cafe["випереджає_план"] and cafe["лишилось_грн"] == 100 and cafe["ціль_на_тиждень_грн"] == 50
    leak = facts["найбільша_протічка"]
    assert leak["середня_покупка_грн"] == 150 and leak["економія_якщо_вдвічі_рідше_грн"] == 375
    assert leak["покупок_якщо_вдвічі_рідше"] == 2
