"""Регресії з аудиту 2026-10-12: кожен тест — конкретний знайдений баг."""
from datetime import datetime
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

from budget_bot.db import repo
from budget_bot.db.models import Account, RecurringPayment, Transaction
from budget_bot.events import handle_webhook_event
from budget_bot.ingest import ingest_item
from tests.factories import client_info, make_item

KYIV = ZoneInfo("Europe/Kyiv")


def ts(d, h=12):
    return int(datetime(2026, 10, d, h, tzinfo=KYIV).timestamp())


async def two_users(s):
    await repo.get_or_create_user(s, 1)
    await repo.get_or_create_user(s, 2)
    await repo.upsert_accounts(s, 1, client_info())
    s.add(Account(id="acc_u2", user_id=2, kind="card", tracked=True, currency_code=980, balance=0,
                  credit_limit=0, title="u2"))
    await s.commit()


async def test_catall_and_setcat_check_owner_and_garbage(session_factory):
    from budget_bot.bot import commands
    from tests.test_coach_handlers import Cb
    async with session_factory() as s:
        await two_users(s)
        s.add(Transaction(id="secret", account_id="acc_u2", time=ts(5), amount=-999_900, operation_amount=-999_900,
                          currency_code=980, balance=0, mcc=5999, original_mcc=5999, hold=False, cashback=0,
                          commission=0, description="Подарунок", category="Інше", excluded=False))
        await s.commit()
    ctx = NS(session_factory=session_factory)
    for data in ("catall:secret:0", "setcat:secret:0"):
        cb = Cb(data, user_id=1)
        await (commands.set_category_always if data.startswith("catall") else commands.set_category)(cb, ctx)
        assert cb.message.edits == [] and "Подарунок" not in str(cb.answered), data
    for data in ("setcat:a:x", "setcat:a", "setcat:a:999", "setcat:a:-1", "catall:a:x"):
        cb = Cb(data)
        await (commands.set_category_always if data.startswith("catall") else commands.set_category)(cb, ctx)
        assert cb.answered == ["Не знайдено"], data
    async with session_factory() as s:
        assert await repo.user_rules(s, 1) == []


async def test_toggle_tracked_only_own(session_factory):
    async with session_factory() as s:
        await two_users(s)
        assert await repo.toggle_tracked(s, "acc_u2", 1) is None
        assert (await s.get(Account, "acc_u2")).tracked is True


async def test_fop_transfer_to_card_is_own_transfer(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        acc = await s.get(Account, "acc_black")
        acc.type = "fop"
        tx, _ = await ingest_item(s, acc, make_item(id="fop1", description="Переказ на картку", mcc=4829,
                                                    originalMcc=4829, amount=-1_000_000, operationAmount=-1_000_000))
        assert tx.category == "Між своїми рахунками" and tx.excluded


async def test_late_hold_event_does_not_overwrite_final(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        acc = await s.get(Account, "acc_black")
        await ingest_item(s, acc, make_item(hold=False, amount=-26_000))
        tx, _ = await ingest_item(s, acc, make_item(hold=True, amount=-25_000))
        assert tx.hold is False and tx.amount == -26_000


async def test_alias_not_adopted_when_original_already_charged(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await repo.add_rule(s, 1, "description", "spotify", "Підписки")
        await repo.add_rule(s, 1, "description", "netflix", "Підписки")
        p = RecurringPayment(user_id=1, description="Netflix", category="Підписки", amount=30_000, day=5,
                             confirmed=True)
        s.add(p)
        acc = await s.get(Account, "acc_black")
        await ingest_item(s, acc, make_item(id="n", time=ts(5), description="Netflix", amount=-30_000,
                                            operationAmount=-30_000))
        await ingest_item(s, acc, make_item(id="s", time=ts(11), description="Spotify", amount=-29_900,
                                            operationAmount=-29_900))
        await s.commit()
        assert p.names() == ["Netflix"]


async def test_income_rule_does_not_swallow_outgoing_transfers(session_factory):
    from budget_bot.domain.categories import Rule, TxText, categorize
    rules = [Rule("description", "іван петров", "Надходження")]
    out = TxText(amount=-200_000, mcc=4829, original_mcc=4829, description="Іван Петров", counter_name=None,
                 comment=None)
    assert categorize(out, rules) != "Надходження"
    inc = TxText(amount=200_000, mcc=4829, original_mcc=4829, description="Іван Петров", counter_name=None,
                 comment=None)
    assert categorize(inc, rules) == "Надходження"


async def test_hold_growing_to_final_rechecks_limit(session_factory):
    async with session_factory() as s:
        user = await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        secret = user.webhook_secret
    updated = []

    async def notify(user, tx):
        pass

    async def after_update(user, account, tx):
        updated.append(tx.amount)

    hold = make_item(id="okko", description="OKKO", mcc=5541, originalMcc=5541, amount=-10_000,
                     operationAmount=-10_000, hold=True)
    final = dict(hold, amount=-150_000, operationAmount=-150_000, hold=False)
    await handle_webhook_event(session_factory, notify, secret, "acc_black", hold, after_update=after_update)
    await handle_webhook_event(session_factory, notify, secret, "acc_black", final, after_update=after_update)
    assert updated == [-150_000]


def test_shop_opportunity_dropped_when_category_already_offered():
    from budget_bot.domain.anomalies import Anomaly
    from budget_bot.domain.leads import find_leads
    from budget_bot.domain.structure import Shift
    cafe = Anomaly("category", "Кафе й ресторани", "Кафе й ресторани", 200_000, 100_000, 9)
    aroma = Shift("count", "Aroma", "Кафе й ресторани", 10, 6, 30_000, 30_000, 120_000)
    keys = [o.key for o in find_leads([cafe], [aroma], {})]
    assert keys == ["save:category:Кафе й ресторани"]
    a1 = Shift("count", "AROMA KAVA", "Розваги", 10, 6, 30_000, 30_000, 120_000)
    a2 = Anomaly("shop", "Aroma Kava", "Розваги", 200_000, 100_000, 9)
    assert len(find_leads([a2], [a1], {})) == 1


def test_ai_never_gets_payment_names_and_verified_is_latest_per_key():
    from budget_bot.bot.opportunities import ai_label, latest_verified
    assert ai_label("payment", "Скасуй «Андрій Коваленко»") == "переглянути регулярний платіж"
    assert ai_label("category", "«Кафе»") == "«Кафе»"
    tracks = [NS(key="k", status="verified", checked_at=t, result=100_000) for t in (1, 2, 3, 4)]
    assert len(latest_verified(tracks)) == 1


def test_short_history_baseline_is_not_dragged_to_zero():
    from budget_bot.domain.analytics import TxRow
    from budget_bot.domain.tracking import covered_monthly
    day = 86_400
    start = 2_000_000_000
    rows = [TxRow(start - d * day, -10_000, "Кафе й ресторани", "Aroma", 0) for d in range(1, 41)]
    spent = lambda rs: -sum(r.amount for r in rs)  # noqa: E731
    assert covered_monthly(rows, start, spent) == 300_000          # 100 грн/день, а не медіана з нулями
    assert covered_monthly(rows[:10], start, spent) == 300_000     # 10 днів → масштаб до 30
    assert covered_monthly(rows[:3], start, spent) is None
