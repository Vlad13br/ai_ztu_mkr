
from budget_bot.bot.texts import format_cushion
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.cushion import essential_monthly, make_cushion


def r(amount, category, planned=False):
    return TxRow(1, amount, category, "x", 0, planned=planned)


def month(groceries, extra=()):
    return [r(-groceries, "Продукти"), r(-50_000, "Кафе й ресторани"), r(9_999_999, "Надходження"), *extra]


def test_essential_monthly_median_overrides_and_recurring():
    months = [month(1_000_000), month(2_000_000, [r(-100_000, "Комуналка й звʼязок")]), month(3_000_000), []]
    assert essential_monthly(months, {}) == 2_100_000
    assert essential_monthly(months, {"Кафе й ресторани": "need"}) == 2_150_000
    assert essential_monthly(months, {}, value_recurring=30_000) == 2_130_000
    planned = [[r(-1_000_000, "Дім", planned=True), r(-10_000, "Продукти")]]
    assert essential_monthly(planned, {}) == 10_000
    assert essential_monthly([[], []], {}) is None


def test_cushion_steps():
    c = make_cushion(0, 2_450_000)
    assert c.months == 0 and (c.next_target, c.next_months) == (2_450_000, 1)
    c = make_cushion(5_000_000, 2_000_000)
    assert c.months == 2.5 and (c.next_target, c.next_months) == (6_000_000, 3)
    assert make_cushion(12_000_000, 2_000_000).next_target is None
    assert make_cushion(100, 0).months is None
    assert make_cushion(100, None) is None


def test_format_cushion():
    text = format_cushion(make_cushion(0, 2_450_000))
    assert "🛡️ <b>Фінансова подушка</b>" in text
    assert "Резерв: 0 грн · необхідні витрати ~24 500 грн/міс → вистачить на 0 міс." in text
    assert "Наступна ціль: 24 500 грн (1 міс.), далі — 3 і 6 місяців" in text
    text = format_cushion(make_cushion(5_000_000, 2_000_000))
    assert "на 2.5 міс." in text and "60 000 грн (3 міс.), далі — 6 місяців" in text
    assert "✅" in format_cushion(make_cushion(12_000_000, 2_000_000))
    assert "/groups" in format_cushion(make_cushion(100, 0))
