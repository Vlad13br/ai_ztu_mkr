from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.chart_data import (
    PaceChart, category_bars, cumulative_by_day, limit_bars, monthly_stacks,
)

KYIV = ZoneInfo("Europe/Kyiv")
PNG = b"\x89PNG"


def r(day, amount, category="Продукти", month=10):
    return TxRow(time=int(datetime(2026, month, day, 12, tzinfo=KYIV).timestamp()), amount=amount,
                 category=category, description="X", cashback=0)


def test_cumulative_by_day_fills_gaps_and_skips_excluded():
    rows = [r(6, -10_000), r(8, -5_000), r(8, -99_000, "Між своїми рахунками"), r(8, -20_000, "Податки")]
    series = cumulative_by_day(rows, date(2026, 10, 6), date(2026, 10, 9), KYIV)
    assert series == [(date(2026, 10, 6), 10_000), (date(2026, 10, 7), 10_000),
                      (date(2026, 10, 8), 15_000), (date(2026, 10, 9), 15_000)]


def test_limit_bars_sorted_by_share():
    rows = [r(7, -90_000, "Кафе й ресторани"), r(7, -100_000)]
    bars = limit_bars(rows, {"Кафе й ресторани": 100_000, "Продукти": 950_000})
    assert bars == [("Кафе й ресторани", 90_000, 100_000), ("Продукти", 100_000, 950_000)]


def test_category_bars_with_monthly_average():
    current = [r(7, -400_000, "Кафе й ресторани"), r(7, -100_000)]
    history = [r(1, -300_000, "Кафе й ресторани", month=8), r(2, -600_000, month=9)]
    bars = category_bars(current, history, months=3)
    assert bars[0] == ("Кафе й ресторани", 400_000, 100_000)
    assert bars[1] == ("Продукти", 100_000, 200_000)


def test_monthly_stacks_top_categories_and_rest():
    months = [((2026, 9), [r(1, -100_000, "Продукти", 9), r(1, -50_000, "Кафе й ресторани", 9),
                           r(1, -10_000, "Дім", 9)]),
              ((2026, 10), [r(1, -80_000, "Продукти"), r(1, -5_000, "Розваги")])]
    labels, categories, matrix = monthly_stacks(months, top_n=2)
    assert labels == ["вер", "жов"]
    assert categories == ["Продукти", "Кафе й ресторани", "Решта"]
    assert matrix == [[100_000, 80_000], [50_000, 0], [10_000, 5_000]]


def test_renderers_return_png():
    from budget_bot import charts
    pace = PaceChart(series=[(date(2026, 10, 6), 0), (date(2026, 10, 11), 950_000)], plan_end=4_000_000,
                     start=date(2026, 10, 6), next_payday=date(2026, 11, 6), today=date(2026, 10, 11),
                     pace=158_000, run_out=date(2026, 10, 27))
    assert charts.render_pace(pace).startswith(PNG)
    assert charts.render_limits([("Кафе й ресторани", 90_000, 100_000), ("Продукти", 1_200_000, 950_000)],
                                0.3).startswith(PNG)
    assert charts.render_categories([("Продукти", 400_000, 300_000), ("Кафе й ресторани", 100_000, 0)],
                                    "Жовтень").startswith(PNG)
    assert charts.render_months(["вер", "жов"], ["Продукти", "Решта"],
                                [[100_000, 80_000], [10_000, 5_000]]).startswith(PNG)


def test_render_handles_empty_data():
    from budget_bot import charts
    assert charts.render_limits([], 0.5).startswith(PNG)
    assert charts.render_categories([], "Жовтень").startswith(PNG)


def test_charts_keyboard():
    from budget_bot.bot.keyboards import charts_keyboard
    data = [b.callback_data for row in charts_keyboard().inline_keyboard for b in row]
    assert data == ["chart:pace", "chart:limits", "chart:cats", "chart:months"]


class Photo:
    def __init__(self):
        self.sent = []

    async def answer_photo(self, photo, caption=None, **kw):
        self.sent.append((photo, caption))

    async def answer(self, text, **kw):
        self.sent.append((None, text))


class Rates:
    async def get(self):
        return 40.0


@pytest.mark.parametrize("kind", ["pace", "limits", "cats", "months"])
async def test_chart_callback_sends_png(session_factory, kind):
    from budget_bot.bot import control
    from budget_bot.db import repo
    from budget_bot.db.models import Transaction
    from tests.factories import client_info
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await repo.set_limit(s, 1, "Продукти", 950_000)
        s.add(Transaction(id="c1", account_id="acc_black", time=int(datetime.now(KYIV).timestamp()) - 3600,
                          amount=-50_000, operation_amount=-50_000, currency_code=980, balance=0, mcc=5411,
                          original_mcc=5411, hold=False, cashback=0, commission=0, description="Ашан",
                          category="Продукти", excluded=False))
        await s.commit()
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, rates=Rates())
    msg = Photo()
    cb = SimpleNamespace(data=f"chart:{kind}", from_user=SimpleNamespace(id=1), message=msg)
    answered = []

    async def answer(text="", **kw):
        answered.append(text)
    cb.answer = answer
    await control.on_chart(cb, ctx)
    photo, caption = msg.sent[0]
    assert photo is not None and photo.data.startswith(PNG) and caption


def test_cumulative_skips_fixed_payments():
    rows = [r(6, -10_000), TxRow(time=r(7, 0).time, amount=-772_000, category="Розстрочка", description="Андрій",
                                 cashback=0)]
    series = cumulative_by_day(rows, date(2026, 10, 6), date(2026, 10, 7), KYIV, exclude_descriptions={"Андрій"})
    assert series[-1][1] == 10_000


def test_category_bars_prorate_usual_spending():
    current = [r(7, -100_000)]
    history = [r(2, -900_000, month=9)]
    assert category_bars(current, history, months=3, fraction=0.2) == [("Продукти", 100_000, 60_000)]


def test_monthly_stacks_marks_partial_month():
    labels, _, _ = monthly_stacks([((2026, 9), [r(1, -1, month=9)]), ((2026, 10), [r(1, -1)])], partial_last=True)
    assert labels == ["вер", "жов*"]
