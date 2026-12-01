from budget_bot.domain.anomalies import Anomaly
from budget_bot.domain.categories import (CAFES, DELIVERY, ENTERTAINMENT, GROCERIES, INSTALLMENT, SHOPPING,
                                          TAXI, UTILITIES)
from budget_bot.domain.leads import find_leads, lead_opportunity
from budget_bot.domain.structure import Shift


def test_taxi_need_category_is_a_lead():
    a = Anomaly("category", TAXI, TAXI, current=280_000, usual=140_000, count=18)
    leads = find_leads([a], [], {})
    assert leads[0].key == f"save:category:{TAXI}" and leads[0].group == "need"
    assert leads[0].facts["за_14_днів_грн"] == 2800 and leads[0].facts["зростання_відсотків"] == 100


def test_installment_and_utilities_never_leads():
    a = Anomaly("category", INSTALLMENT, INSTALLMENT, current=500_000, usual=100_000, count=2)
    u = Anomaly("category", UTILITIES, UTILITIES, current=300_000, usual=100_000, count=2)
    assert find_leads([a, u], [], {}) == []


def test_limit_and_order_by_score():
    many = [Anomaly("category", c, c, current=(i + 2) * 100_000, usual=100_000, count=5)
            for i, c in enumerate([CAFES, DELIVERY, TAXI, GROCERIES, ENTERTAINMENT, SHOPPING])]
    leads = find_leads(many, [], {})
    assert len(leads) == 5 and [l.score for l in leads] == sorted((l.score for l in leads), reverse=True)


def test_shop_dropped_when_category_is_lead_and_opportunity_keeps_key():
    cafe = Anomaly("category", CAFES, CAFES, 200_000, 100_000, 9)
    aroma = Shift("count", "Aroma", CAFES, 10, 6, 30_000, 30_000, 120_000)
    small = Shift("small", "Дрібні покупки", None, 30, 10, 0, 0, 140_000)
    leads = find_leads([cafe], [aroma, small], {})
    assert [l.key for l in leads] == [f"save:category:{CAFES}", "save:small:Дрібні покупки"]
    o = lead_opportunity(leads[0], "t", leads[0].amount)
    assert (o.kind, o.key, o.target_kind, o.target_name, o.target_category, o.effort) == (
        "save", leads[0].key, "category", CAFES, CAFES, 3)
