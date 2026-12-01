from budget_bot.bot.texts import format_analysis
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.results import ANOMALY, LIMIT, WEEKLY_GOAL, focus_items, month_results

DAY = 86_400
START = 2_000_000_000


def r(days_from_start, amount, category="Таксі й транспорт", desc="Uklon"):
    return TxRow(START + days_from_start * DAY, amount, category, desc, 0)


def test_focus_items_dedup_and_priority():
    items = focus_items([("category_week", "Таксі й транспорт"), ("shop_visits", "MAGAZYN GYRMAN")],
                        ["anomaly:category:Таксі й транспорт:2026-09-20", "anomaly:shop:Bar: Club:2026-09-21",
                         "anomaly:category:Здоровʼя:2026-09-25", "anomaly:broken"],
                        {"Таксі й транспорт": 100_000, "Кафе й ресторани": 300_000})
    assert items == [("category", "Таксі й транспорт", WEEKLY_GOAL), ("shop", "MAGAZYN GYRMAN", WEEKLY_GOAL),
                     ("shop", "Bar: Club", ANOMALY), ("category", "Здоровʼя", ANOMALY),
                     ("category", "Кафе й ресторани", LIMIT)]


def history(per_chunk: dict[int, int], **kw):
    """chunk 0 — 30 днів одразу перед місяцем, 1 і 2 — раніше."""
    return [r(-30 * chunk - 5, -amount, **kw) for chunk, amount in per_chunk.items()]


def test_month_results_median_threshold_best_and_savings():
    hist = (history({0: 200_000, 1: 180_000, 2: 900_000})                       # медіана 200 000
            + history({0: 100_000, 1: 100_000, 2: 100_000}, category="Кафе й ресторани", desc="Aroma")
            + [r(-10, -300_000, "Відкладено", "На банку"), r(-89, 1_000_000, "Надходження", "Зарплата")])
    rows = ([r(3, -130_000), r(4, 5_000, "Кафе й ресторани", "Aroma"), r(5, -104_000, "Кафе й ресторани", "Aroma"),
             r(6, -440_000, "Відкладено", "На банку"), r(7, -80_000, "Покупки", "MAGAZYN GYRMAN"),
             r(8, -80_000, "Покупки", "MAHAZYN HURMAN")])
    items = [("category", "Таксі й транспорт", WEEKLY_GOAL), ("category", "Кафе й ресторани", LIMIT),
             ("shop", "MAGAZYN GYRMAN", ANOMALY)]
    res = month_results(items, rows, hist, START, 30)
    assert [p["що"] for p in res["пункти"]] == ["Таксі й транспорт", "MAGAZYN GYRMAN"]   # кафе: −10 грн — шум
    taxi = res["пункти"][0]
    assert (taxi["витрачено_грн"], taxi["звично_грн"], taxi["зміна_грн"]) == (1_300, 2_000, -700)
    assert res["пункти"][1]["зміна_грн"] == 1_600                                      # два написання — один магазин
    assert res["найкраще"] == "Таксі й транспорт"
    assert (res["відкладено_грн"], res["відкладено_місяцем_раніше_грн"]) == (4_400, 3_000)


def test_month_results_scaled_to_period_and_empty():
    res = month_results([("category", "Таксі й транспорт", LIMIT)], [r(1, -100_000)],
                        history({0: 300_000, 1: 300_000, 2: 300_000}) + [r(-89, 1, "Надходження", "x")], START, 31)
    assert res["пункти"][0]["звично_грн"] == 3_100
    assert month_results([], [r(1, -100_000)], [], START, 30) is None
    only_growth = month_results([("category", "Таксі й транспорт", ANOMALY)], [r(1, -500_000)],
                                history({0: 100_000, 1: 100_000, 2: 100_000}), START, 30)
    assert "найкраще" not in only_growth


def test_format_analysis_results_block():
    facts = {"період": "06.09–05.10", "витрачено_грн": 30_000,
             "результати": {"пункти": [{"що": "Таксі й транспорт", "звідки": WEEKLY_GOAL, "витрачено_грн": 1_300,
                                        "звично_грн": 2_000, "зміна_грн": -700},
                                       {"що": "Здоровʼя", "звідки": ANOMALY, "витрачено_грн": 3_100,
                                        "звично_грн": 1_500, "зміна_грн": 1_600}],
                            "відкладено_грн": 4_470, "відкладено_місяцем_раніше_грн": 3_370,
                            "найкраще": "Таксі й транспорт"}}
    text = format_analysis(facts)
    assert "📈 <b>Результат за місяць</b>" in text and "не все тут заслуга бота" in text
    assert "• Таксі й транспорт: 1 300 грн замість ~2 000 грн (−700 грн) — тижнева ціль" in text
    assert "(+1 600 грн) — було відхилення" in text
    assert "Відкладено 4 470 грн — на 1 100 грн більше, ніж місяцем раніше" in text
    assert "Найкраще спрацювало: «Таксі й транспорт»." in text
