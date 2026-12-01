from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from budget_bot.bot.texts import format_report
from budget_bot.domain.analytics import (
    MonthReport, TxRow, build_report, month_bounds, parse_month_arg, shift_month,
)

KYIV = ZoneInfo("Europe/Kyiv")


def row(amount, category, description="X", cashback=0):
    return TxRow(time=0, amount=amount, category=category, description=description, cashback=cashback)


def test_month_bounds_uses_kyiv_time():
    start, end = month_bounds(2026, 10, KYIV)
    assert start == int(datetime(2026, 9, 30, 21, tzinfo=timezone.utc).timestamp())   # UTC+3 літо
    assert end == int(datetime(2026, 10, 31, 22, tzinfo=timezone.utc).timestamp())    # UTC+2 зима


def test_shift_month():
    assert shift_month(2026, 1, -1) == (2025, 12)
    assert shift_month(2026, 11, 2) == (2027, 1)


@pytest.mark.parametrize("arg,expected", [
    (None, (2026, 10)), ("", (2026, 10)), ("9", (2026, 9)), ("11", (2025, 11)),
    ("2026-03", (2026, 3)), ("03.2026", (2026, 3)),
])
def test_parse_month_arg(arg, expected):
    assert parse_month_arg(arg, date(2026, 10, 11)) == expected


@pytest.mark.parametrize("arg", ["13", "abc", "2026-13", "0"])
def test_parse_month_arg_invalid(arg):
    with pytest.raises(ValueError):
        parse_month_arg(arg, date(2026, 10, 11))


def sample_report() -> MonthReport:
    current = [
        row(-10_000, "Продукти", "Сільпо", cashback=100),
        row(-5_000, "Продукти", "АТБ"),
        row(1_000, "Продукти", "Сільпо"),            # повернення
        row(-5_000, "Кафе й ресторани", "Aroma Kava"),
        row(-20_000, "Відкладено", "На банку"),
        row(500_000, "Надходження", "Зарплата"),
    ]
    previous = [[row(-12_000, "Продукти")], [], [row(-8_000, "Продукти")]]
    return build_report(2026, 10, current, previous)


def test_build_report_totals():
    r = sample_report()
    assert r.total_spent == 19_000
    assert [(c.category, c.spent) for c in r.categories] == [("Продукти", 14_000), ("Кафе й ресторани", 5_000)]
    assert r.categories[0].share == pytest.approx(14_000 / 19_000)
    assert r.categories[0].avg_prev == 10_000
    assert r.categories[1].avg_prev == 0
    assert r.prev_avg_total == 10_000
    assert r.saved == 20_000
    assert r.cashback == 100


def test_top_merchants_sorted():
    r = sample_report()
    assert r.top_merchants[0] == ("Сільпо", 9_000)
    assert {m for m, _ in r.top_merchants} == {"Сільпо", "АТБ", "Aroma Kava"}


def test_build_report_no_previous():
    r = build_report(2026, 10, [row(-100, "Інше")], [[], [], []])
    assert r.prev_avg_total is None and r.categories[0].avg_prev is None


def test_format_report_contents():
    text = format_report(sample_report())
    assert "Жовтень 2026" in text
    assert "190 грн" in text
    assert "Продукти" in text and "74%" in text
    assert "Відкладено в банки: <b>200 грн</b>" in text


def test_format_report_escapes_html():
    r = build_report(2026, 10, [row(-100, "Інше", "<b>Shop & Co</b>")], [[], [], []])
    text = format_report(r)
    assert "&lt;b&gt;Shop &amp; Co&lt;/b&gt;" in text


def test_format_report_empty_month():
    text = format_report(build_report(2026, 10, [], [[], [], []]))
    assert "витрат не знайдено" in text
