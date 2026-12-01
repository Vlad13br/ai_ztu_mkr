from datetime import datetime
from zoneinfo import ZoneInfo

from budget_bot.alerts import check_limit
from budget_bot.db import repo
from budget_bot.db.models import Transaction
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 10, 20, 12, tzinfo=KYIV)


def tx(id_, amount, category="Кафе й ресторани"):
    return Transaction(id=id_, account_id="acc_black", time=int(NOW.timestamp()) - 60, amount=amount,
                       operation_amount=amount, currency_code=980, balance=0, mcc=5812, original_mcc=5812,
                       hold=False, cashback=0, commission=0, description="Кафе", counter_name=None,
                       comment=None, category=category, excluded=False, mark=None)


async def setup(s):
    u = await repo.get_or_create_user(s, 1)
    u.payday = 5
    await repo.upsert_accounts(s, 1, client_info())
    await repo.set_limit(s, 1, "Кафе й ресторани", 300_000)
    await s.commit()
    return u


async def test_limit_alert_once_highest_threshold(session_factory):
    async with session_factory() as s:
        u = await setup(s)
        t = tx("a", -330_000)
        s.add(t)
        await s.commit()
        assert await check_limit(s, u, t, NOW) == (100, 330_000, 300_000)
        await s.commit()
        assert await check_limit(s, u, t, NOW) is None        # повторно — ні


async def test_no_limit_no_alert(session_factory):
    async with session_factory() as s:
        u = await setup(s)
        t = tx("b", -100_000, "Розваги")
        s.add(t)
        await s.commit()
        assert await check_limit(s, u, t, NOW) is None


async def test_below_first_threshold_no_alert(session_factory):
    async with session_factory() as s:
        u = await setup(s)
        t = tx("c", -100_000)
        s.add(t)
        await s.commit()
        assert await check_limit(s, u, t, NOW) is None


class FakeBot:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text, **kw):
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append((text, kw))


class FakeRates:
    async def get(self):
        return 40.0


def make_ctx(session_factory, bot):
    from types import SimpleNamespace
    return SimpleNamespace(tz=KYIV, session_factory=session_factory, bot=bot, rates=FakeRates())


def usd_salary(when):
    t = tx("sal", 150_000, "Надходження")
    t.account_id, t.description, t.excluded, t.time = "acc_usd", "Від: Acme LLC", True, int(when.timestamp())
    return t


async def test_salary_notice_sent_once(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        u.salary_pattern = "acme"
        (await s.get(Account, "acc_usd")).tracked = True
        t = usd_salary(NOW)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_usd")
    bot = FakeBot()
    hook = make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)
    await hook(u, acc, t)
    await hook(u, acc, t)
    assert len(bot.sent) == 1 and "Зарплата" in bot.sent[0][0]


async def test_usd_non_salary_tx_sends_nothing(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        acc = await s.get(Account, "acc_usd")
    bot = FakeBot()
    t = tx("u", -10_000)
    t.account_id = "acc_usd"
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)(u, acc, t)
    assert bot.sent == []


async def test_limit_alert_is_silent_in_quiet_hours(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    night = datetime(2026, 10, 20, 23, 30, tzinfo=KYIV)
    async with session_factory() as s:
        u = await setup(s)
        t = tx("n", -330_000)
        t.time = int(night.timestamp()) - 60
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: night)(u, acc, t)
    assert len(bot.sent) == 1 and bot.sent[0][1].get("disable_notification") is True


async def test_after_ingest_swallows_telegram_errors(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        t = tx("e", -330_000)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    await make_after_ingest(make_ctx(session_factory, FakeBot(fail=True)), now=lambda: NOW)(u, acc, t)


async def test_raising_limit_rearms_thresholds(session_factory):
    async with session_factory() as s:
        u = await setup(s)
        t = tx("r1", -330_000)
        s.add(t)
        await s.commit()
        assert (await check_limit(s, u, t, NOW))[0] == 100
        await repo.set_limit(s, 1, "Кафе й ресторани", 320_000)
        await s.commit()
        assert (await check_limit(s, u, t, NOW))[0] == 100    # новий ліміт — нові пороги


async def test_limit_alert_only_at_100(session_factory):
    async with session_factory() as s:
        u = await setup(s)
        t = tx("p80", -250_000)   # 83% ліміту 3 000 — уже не повідомляємо
        s.add(t)
        await s.commit()
        assert await check_limit(s, u, t, NOW) is None


def grocery(id_, amount, when):
    t = tx(id_, amount, "Продукти")
    t.description, t.time = "Ашан", int(when.timestamp())
    return t


async def seed_history(s):
    for i, day in enumerate((1, 3, 5, 7)):
        s.add(grocery(f"h{i}", -50_000, datetime(2026, 10, day, 12, tzinfo=KYIV)))


async def test_unusual_purchase_gets_question(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        await seed_history(s)
        t = grocery("big", -145_000, NOW)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)(u, acc, t)
    [(text, kw)] = bot.sent
    assert "заплановано" in text and "1 450 грн" in text
    assert kw["reply_markup"].inline_keyboard[0][0].callback_data == "intent:big:p"


async def test_usual_purchase_no_question(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        await seed_history(s)
        t = grocery("norm", -50_000, NOW)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)(u, acc, t)
    assert bot.sent == []


async def test_no_question_in_quiet_hours(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    night = datetime(2026, 10, 20, 23, 50, tzinfo=KYIV)
    async with session_factory() as s:
        u = await setup(s)
        await seed_history(s)
        t = grocery("nq", -145_000, night)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: night)(u, acc, t)
    assert bot.sent == []


async def test_question_cap_three_per_day(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        await seed_history(s)
        txs = [grocery(f"q{i}", -145_000 - i, NOW) for i in range(5)]
        s.add_all(txs)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    hook = make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)
    for t in txs:
        await hook(u, acc, t)
    assert len([m for m in bot.sent if "заплановано" in m[0]]) == 3


def income(id_, desc, amount=60_000, category="Надходження", mark=None):
    t = tx(id_, amount, category)
    t.description, t.excluded, t.mark, t.mcc = desc, True, mark, 4829
    return t


async def run_hook(session_factory, t, account_id="acc_black", pattern=None):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await setup(s)
        u.salary_pattern = pattern
        s.add(t)
        await s.commit()
        acc = await s.get(Account, account_id)
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)(u, acc, t)
    return bot.sent


async def test_unknown_income_asks_source(session_factory):
    [(text, kw)] = await run_hook(session_factory, income("i1", "Від: Ілля Маркевич"))
    assert "Що це" in text and kw["reply_markup"].inline_keyboard[0][0].callback_data == "inc:i1:d"


async def test_known_income_kinds_are_not_asked(session_factory):
    assert await run_hook(session_factory, income("c1", "Виведення кешбеку 199.88₴")) == []


async def test_remembered_income_not_asked(session_factory):
    assert await run_hook(session_factory, income("m1", "Від: Ілля Маркевич", mark="rule")) == []


async def test_refund_and_own_transfer_not_asked(session_factory):
    assert await run_hook(session_factory, income("o1", "З гривневого рахунку ФОП", category="Між своїми рахунками")) == []
    assert await run_hook(session_factory, income("u1", "Скасування. Uklon", category="Таксі й транспорт")) == []


async def test_auto_limit_drift_does_not_rearm_thresholds(session_factory, monkeypatch):
    from budget_bot import alerts
    async with session_factory() as s:
        u = await setup(s)
        await repo.set_limit(s, 1, "Кафе й ресторани", None)          # лише автоматичний
        await s.commit()
        t = tx("r1", -330_000)
        s.add(t)
        await s.commit()
        limits = iter([{"Кафе й ресторани": 300_000}, {"Кафе й ресторани": 310_000}])

        async def fake_limits(*a):
            return next(limits)
        monkeypatch.setattr(alerts, "period_limits", fake_limits)
        assert (await check_limit(s, u, t, NOW))[0] == 100
        assert await check_limit(s, u, t, NOW) is None                 # автоліміт зрушив — не дублюємо


async def _pace_setup(s, spent):
    from budget_bot.domain.forecast import pay_period
    u = await setup(s)
    period = pay_period(NOW.date(), [], u.payday)
    await repo.set_period_income(s, 1, period.start, 25_000, 1_000_000)
    t = tx("big", -spent, "Дім")   # разове теж рахується в темп
    s.add(t)
    await s.commit()
    return u, t


async def test_pace_alert_once_per_threshold(session_factory):
    from budget_bot.alerts import check_pace
    async with session_factory() as s:
        u, _ = await _pace_setup(s, 600_000)        # 60% грошей на 16-й день з 31
        threshold, snap = await check_pace(s, u, NOW, 40.0)
        await s.commit()
        assert threshold == 50 and snap.life_pool == 1_000_000
        assert await check_pace(s, u, NOW, 40.0) is None


async def test_pace_quiet_when_on_track_or_no_income(session_factory):
    from budget_bot.alerts import check_pace
    async with session_factory() as s:
        u, _ = await _pace_setup(s, 510_000)        # 51% грошей за 52% часу
        assert await check_pace(s, u, NOW, 40.0) is None
    async with session_factory() as s:
        await s.execute(__import__("sqlalchemy").text("DELETE FROM period_incomes"))
        await s.execute(__import__("sqlalchemy").text("UPDATE transactions SET amount = -900000"))
        await s.commit()
        assert await check_pace(s, u, NOW, 40.0) is None


async def test_after_ingest_sends_pace_alert(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u, t = await _pace_setup(s, 800_000)
        acc = await s.get(Account, "acc_black")
    bot = FakeBot()
    await make_after_ingest(make_ctx(session_factory, bot), now=lambda: NOW)(u, acc, t)
    texts = [m[0] if isinstance(m, tuple) else m for m in bot.sent]
    assert any("Пішло 80% грошей на життя" in str(x) for x in texts)
