"""Демо без Monobank/Telegram: дані через справжній інгест, відповіді — тим самим кодом, що й у боті."""
import asyncio
import shutil
import sqlite3
from datetime import datetime

import pytest

from budget_bot import demo
from budget_bot.ai.client import AIResult
from budget_bot.domain.categories import DELIVERY, INSTALLMENT, OTHER, TAXI

NOW = datetime.now(demo.TZ)   # демо завжди відносно «зараз» (як і в боті: зарплата шукається від time.time())


def no_ai() -> demo.DemoSettings:
    return demo.DemoSettings(_env_file=None, openai_api_key="", openai_api_keys=[], ai_providers=[])


@pytest.fixture(scope="module")
def seeded_template(tmp_path_factory):
    db = tmp_path_factory.mktemp("demo") / "template.db"
    asyncio.run(demo.seed(db, NOW))   # інгест ~200 операцій — один раз на модуль
    return db


@pytest.fixture
def seeded(seeded_template, tmp_path):
    db = tmp_path / "demo.db"
    shutil.copy(seeded_template, db)
    return db


def test_items_are_deterministic_and_not_in_future():
    a, b = demo.demo_items(NOW), demo.demo_items(NOW)
    assert a == b and a
    assert all(it["time"] <= NOW.timestamp() for it in a)
    assert len({it["id"] for it in a}) == len(a)


def test_morning_taxi_grows_in_last_30_days():
    """Сценарій демо: у будні до 9:00 таксі стало частим — саме це має знайти агент."""
    cut = NOW.timestamp() - 30 * 86400
    morning = [it for it in demo.demo_items(NOW) if it["mcc"] == 4121
               and datetime.fromtimestamp(it["time"], demo.TZ).hour < 9]
    recent = sum(it["time"] > cut for it in morning)
    older_per_30 = sum(it["time"] <= cut for it in morning) / 3
    assert recent > 3 * older_per_30


async def test_seed_runs_real_categorization(seeded):
    with sqlite3.connect(seeded) as c:
        cats = dict(c.execute("select category, count(*) from transactions group by 1").fetchall())
        installment = c.execute("select total_payments, confirmed from recurring_payments where description=?",
                                (demo.INSTALLMENT_DESC,)).fetchone()
        confirmed = {r[0] for r in c.execute("select description from recurring_payments where confirmed=1")}
        latest_other = c.execute("select description from transactions where category=? order by time desc",
                                 (OTHER,)).fetchone()
    assert cats[TAXI] > 20 and cats[DELIVERY] > 5 and cats[INSTALLMENT] >= 3
    assert installment == (12, 1)
    assert confirmed <= demo.MONTHLY_DESCS
    assert latest_other == (demo.UNCLEAR_SHOP,)


async def test_reseed_overwrites(seeded):
    await demo.seed(seeded, NOW)
    with sqlite3.connect(seeded) as c:
        assert c.execute("select count(*) from users").fetchone() == (1,)


async def test_ask_without_ai_gives_code_template(seeded):
    engine, ctx = await demo.open_ctx(seeded, no_ai())
    try:
        text = await demo.do_ask(ctx, "скільки я витратив на таксі за 30 днів?")
    finally:
        await demo.close_ctx(engine, ctx)
    assert "<b>" not in text and "Покупка за" not in text   # «30 днів» — не ціна покупки


async def test_tips_without_ai_show_taxi_lead(seeded):
    engine, ctx = await demo.open_ctx(seeded, no_ai())
    try:
        text = await demo.do_tips(ctx, NOW)
    finally:
        await demo.close_ctx(engine, ctx)
    assert "Таксі" in text and "[💪 Спробую]" in text


async def test_categorize_shows_ai_suggestion(seeded):
    class FakeFast:
        enabled = True

        async def complete(self, system, user, max_tokens=350):
            assert demo.UNCLEAR_SHOP in user
            return AIResult('{"category": "Кафе й ресторани", "confidence": 0.9}', 40, 10, 0, "gpt-4.1-mini")

        async def aclose(self):
            pass

    engine, ctx = await demo.open_ctx(seeded, no_ai())
    ctx.ai_fast = FakeFast()
    try:
        text = await demo.do_categorize(ctx)
        log = await demo.do_log(ctx)
    finally:
        await demo.close_ctx(engine, ctx)
    assert "Схоже на" in text and "Кафе й ресторани" in text and "✅ Так" in text
    assert "categorize" in log


def test_plain_strips_telegram_html():
    assert demo.plain("<b>1 000 грн</b> &lt;ok&gt;") == "1 000 грн <ok>"


def test_cli_seed(tmp_path):
    db = tmp_path / "x.db"
    assert demo.main(["--db", str(db), "seed"]) == 0 and db.exists()
