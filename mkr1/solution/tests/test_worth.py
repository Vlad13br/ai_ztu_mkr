from budget_bot.domain.analytics import TxRow
from budget_bot.domain.worth import worth_candidates

NOW = 2_000_000_000
DAY = 86_400


def r(days_ago, amount, category="Покупки", desc="Rozetka", id_=None, intent=None, worth=None, mcc=5999):
    return TxRow(NOW - days_ago * DAY, amount, category, desc, 0, intent, id_ or f"{desc}{days_ago}{amount}",
                 mcc, worth=worth)


def test_worth_candidates_selection():
    rows = [r(2, -100_000, id_="fresh"), r(3, -40_000, id_="d3"), r(7, -90_000, id_="d7"),
            r(8, -100_000, id_="old"), r(4, -29_900, id_="cheap"), r(4, -50_000, "Продукти", id_="need"),
            r(5, -10_000, "Кафе й ресторани", id_="imp", intent="impulse"), r(5, -60_000, id_="asked"),
            r(5, -60_000, id_="rated", worth="yes"), r(5, -80_000, "Розстрочка", "Андрій", id_="fixed"),
            r(5, -70_000, "Інше", "Viktoriia S.", id_="p2p", mcc=4829), r(5, 70_000, id_="refund")]
    picked = worth_candidates(rows, {"asked"}, NOW, fixed={"Андрій"})
    assert [x.id for x in picked] == ["d7", "d3"]
    everything = worth_candidates(rows, {"asked", "d7", "d3"}, NOW, fixed={"Андрій"})
    assert [x.id for x in everything] == ["imp"]
