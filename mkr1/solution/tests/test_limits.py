from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.limits import (
    LIMITED, auto_limits, category_spent, crossed_thresholds, limit_rows, limit_spent, merge_limits, monthly_blocks,
    round_up, usual_monthly,
)

KYIV = ZoneInfo("Europe/Kyiv")
START = date(2026, 10, 6)


def row(amount, category="Кафе й ресторани", d: date | None = None):
    t = int(datetime(d.year, d.month, d.day, 12, tzinfo=KYIV).timestamp()) if d else 0
    return TxRow(time=t, amount=amount, category=category, description="X", cashback=0)


def history(*cafe_per_block, days=90):
    """Щодня продукти по 100 грн; кафе — одна сума в кожному 30-денному блоці перед START (найближчий перший)."""
    rows = [row(-10_000, "Продукти", START - timedelta(days=i + 1)) for i in range(days)]
    rows += [row(-a, "Кафе й ресторани", START - timedelta(days=30 * i + 10)) for i, a in enumerate(cafe_per_block)]
    return rows


def test_crossed_thresholds():
    assert crossed_thresholds(140_000, 300_000) == []
    assert crossed_thresholds(150_000, 300_000) == [50]
    assert crossed_thresholds(330_000, 300_000) == [50, 80, 100]


def test_zero_limit_never_crosses():
    assert crossed_thresholds(100, 0) == []


def test_round_up_to_100_uah():
    assert round_up(1_020_001) == 1_030_000 and round_up(1_000_000) == 1_000_000


def test_category_spent_nets_refunds():
    rows = [row(-50_000), row(10_000), row(-7_000, "Продукти")]
    assert category_spent(rows, "Кафе й ресторани") == 40_000


def test_spent_by_category_is_public():
    assert spent_by_category([row(-5_000)]) == {"Кафе й ресторани": 5_000}


def test_auto_limit_is_median_of_blocks_rounded_up():
    blocks = monthly_blocks(history(300_000, 900_000, 412_345), START, KYIV)
    assert len(blocks) == 3
    limits = auto_limits(blocks)
    assert limits["Кафе й ресторани"] == 420_000          # медіана 412 345 → вгору до 100 грн
    assert limits["Продукти"] == 300_000                   # 30 днів × 100 грн
    assert "Одяг і взуття" not in limits                  # великі категорії без ліміту


def test_blocks_only_covered_by_history():
    assert len(monthly_blocks(history(300_000, days=40), START, KYIV)) == 1
    assert monthly_blocks(history(days=20), START, KYIV) == []
    assert auto_limits([]) == {}


def test_manual_overrides_auto_but_not_for_big():
    merged = merge_limits({"Кафе й ресторани": 300_000, "Продукти": 900_000, "Розваги": 100_000},
                          {"Кафе й ресторани": 200_000, "Дім": 100_000, "Розваги": 0})
    assert merged == {"Кафе й ресторани": 200_000, "Продукти": 900_000}   # 0 — ліміт вимкнено


def test_limited_is_every_daily_category():
    assert {"Продукти", "Авто й пальне", "Підписки", "Інше", "Зняття готівки", "Перекази людям"} <= set(LIMITED)
    assert not {"Одяг і взуття", "Дім", "Податки", "Розстрочка", "Відкладено"} & set(LIMITED)


def test_large_transfer_is_not_counted_against_limit():
    rows = [row(-50_000, "Перекази людям"), row(-1_500_000, "Перекази людям"), row(-120_000, "Інше")]
    assert limit_spent(rows) == {"Перекази людям": 50_000}
    assert category_spent(rows, "Перекази людям") == 50_000


def test_limit_rows_split_daily_and_big():
    blocks = [{"Дім": 50_000, "Подарунки": 0}] * 3
    current = {"Продукти": 400_000, "Дім": 307_200, "Подарунки": 492_500, "Податки": 190_000, "Розстрочка": 772_000}
    daily, big, off = limit_rows(current, current, blocks, {"Продукти": 1_000_000, "Кафе й ресторани": 300_000},
                                 {"Кафе й ресторани": 300_000, "Розваги": 0})
    assert off == ["Розваги"]
    assert daily == [("Продукти", 400_000, 1_000_000, False), ("Кафе й ресторани", 0, 300_000, True)]
    assert big == [("Подарунки", 492_500, 0), ("Дім", 307_200, 50_000)]   # без розстрочки й податків
    assert usual_monthly([], "Дім") is None


async def test_limit_command_manual_auto_and_big(session_factory):
    from types import SimpleNamespace
    from budget_bot.bot.control import cmd_limit
    from budget_bot.db import repo
    from tests.test_coach_handlers import Msg
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory)

    async def run(args):
        msg = Msg()
        await cmd_limit(msg, SimpleNamespace(args=args), ctx)
        return msg.answers[-1]

    assert "твій ліміт 3 000 грн" in await run("кафе 3000")
    async with session_factory() as s:
        assert await repo.limits_for(s, 1) == {"Кафе й ресторани": 300_000}
    assert "знову автоматичний" in await run("кафе авто")
    assert "велика чи разова" in await run("одяг 2000")
    async with session_factory() as s:
        assert await repo.limits_for(s, 1) == {}
    assert "ліміт вимкнено" in await run("розваги 0")
    async with session_factory() as s:
        assert await repo.limits_for(s, 1) == {"Розваги": 0}
    assert "Ліміти на щоденне" in await run(None)
