from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.structure import describe, structure_shifts

KYIV = ZoneInfo("Europe/Kyiv")
START = datetime(2026, 9, 12, 12, tzinfo=KYIV)     # поточний 30-денний період: 12.09–11.10 (сб = 13.09)


def row(day_offset: float, amount, category="Продукти", desc="Ашан", mcc=5411) -> TxRow:
    return TxRow(int((START + timedelta(days=day_offset)).timestamp()), amount, category, desc, 0, mcc=mcc)


def spread(chunk: int, n: int, amount: int, weekday_only=True, **kw) -> list[TxRow]:
    """n покупок у відрізку: chunk = 0 — поточний, 1..3 — попередні 30-денні."""
    base = -30 * chunk
    days = [d for d in range(30) if not weekday_only or (START + timedelta(days=base + d)).weekday() < 5]
    return [row(base + days[i % len(days)] + 0.01 * i, -amount, **kw) for i in range(n)]


def history(n=24, amount=45_000, **kw):
    return [r for c in (1, 2, 3) for r in spread(c, n, amount, **kw)]


def shifts(now, hist):
    return structure_shifts(now, hist, int(START.timestamp()), 30, KYIV)


def test_check_driven_growth():
    [s] = shifts(spread(0, 24, 54_000), history())
    assert (s.kind, s.name, s.count_now, s.count_usual, s.check_usual, s.check_now) == \
           ("check", "Продукти", 24, 24, 45_000, 54_000)
    assert s.month_delta == 24 * 9_000
    assert describe(s) == ("Продукти: покупок стільки ж (24), але середній чек 450 грн → 540 грн (+20%) "
                           "— ~+2 160 грн/міс")


def test_count_driven_growth():
    cafe = dict(category="Кафе й ресторани", desc="Aroma", mcc=5812)
    [s] = shifts(spread(0, 10, 30_000, **cafe), history(6, 30_000, **cafe))
    assert s.kind == "count" and s.count_usual == 6 and s.count_now == 10
    assert describe(s) == "Кафе й ресторани: чек той самий (~300 грн), але покупок 6 → 10 — ~+1 200 грн/міс"


def test_noise_and_few_purchases_are_quiet():
    assert shifts(spread(0, 24, 47_000), history()) == []                 # +4% — шум
    assert shifts(spread(0, 3, 90_000), history(3, 45_000)) == []          # 3 покупки
    assert shifts(spread(0, 24, 54_000), history()[:24]) == []             # нема всіх трьох відрізків


def test_refunds_do_not_change_count_or_check():
    now = spread(0, 24, 54_000) + [row(5, 54_000)]
    [s] = shifts(now, history())
    assert s.count_now == 24 and s.check_now == 54_000


def test_shop_only_when_category_normal():
    a, b = dict(desc="MAGAZYN GYRMAN"), dict(desc="Сільпо")
    hist = history(12, 45_000, **a) + history(12, 45_000, **b)
    now = spread(0, 12, 60_000, **a) + [row(1, -45_000 * 12 + 15_000 * 12 + 1, **b)] + spread(0, 11, 1_000, **b)
    found = shifts(now, hist)
    assert [(s.kind, s.name) for s in found if s.kind in ("check", "count")] == [("check", "MAGAZYN GYRMAN")]
    shop = next(s for s in found if s.kind == "check")
    assert describe(shop).startswith("«MAGAZYN GYRMAN» (Продукти)")


def test_small_purchases_and_weekends():
    small = dict(category="Кафе й ресторани", desc="Кава", mcc=5814)
    hist = history(10, 6_000, **small) + history(4, 200_000)
    now = spread(0, 30, 6_000, weekday_only=False, **small) + spread(0, 4, 200_000)
    kinds = {s.kind: s for s in shifts(now, hist)}
    assert kinds["small"].count_usual == 10 and kinds["small"].count_now == 30
    assert "Дрібних покупок (до 200 грн): 10 → 30" in describe(kinds["small"])
    weekend_now = spread(0, 4, 200_000) + [row(d, -150_000) for d in (1, 8, 15, 22)]   # суботи
    w = {s.kind: s for s in shifts(weekend_now, history(4, 200_000))}["weekend"]
    assert w.share_usual == 0 and w.share_now > 0.4 and describe(w).startswith("Вихідні: 0% → ")


def test_shift_analysis_text():
    from budget_bot.bot.texts import format_analysis
    found = shifts(spread(0, 24, 54_000), history())
    assert found[0].kind == "check" and found[0].month_delta == 216_000
    text = format_analysis({"період": "06.09–05.10", "витрачено_грн": 30_000,
                            "приховане_зростання": [{"опис": describe(found[0]), "за_місяць_грн": 2_160}]})
    assert "🔬 <b>Приховане зростання</b>" in text and "• Продукти: покупок стільки ж (24)" in text
