from budget_bot.db import repo
from budget_bot.db.models import Account
from budget_bot.ingest import ingest_item, item_to_fields
from tests.factories import client_info, make_item


async def setup_account(s):
    await repo.get_or_create_user(s, 1)
    await repo.upsert_accounts(s, 1, client_info())
    return await s.get(Account, "acc_black")


def test_item_to_fields_defaults():
    f = item_to_fields("acc", {"id": "x", "time": 5, "amount": -100, "description": "A", "mcc": 5411})
    assert f["operation_amount"] == -100 and f["original_mcc"] == 5411
    assert f["counter_name"] is None and f["hold"] is False and f["cashback"] == 0


async def test_new_item_created_and_categorized(session_factory):
    async with session_factory() as s:
        acc = await setup_account(s)
        tx, created = await ingest_item(s, acc, make_item())
        await s.commit()
        assert created is True
        assert tx.category == "Продукти" and tx.excluded is False and tx.amount == -25_000


async def test_duplicate_updates_amount_but_keeps_category(session_factory):
    async with session_factory() as s:
        acc = await setup_account(s)
        tx, _ = await ingest_item(s, acc, make_item(hold=True))
        tx.category = "Кафе й ресторани"   # користувач змінив вручну
        await s.commit()
        tx2, created = await ingest_item(s, acc, make_item(hold=False, amount=-26_000))
        await s.commit()
        assert created is False
        assert tx2.amount == -26_000 and tx2.hold is False
        assert tx2.category == "Кафе й ресторани"


async def test_user_rule_applied(session_factory):
    async with session_factory() as s:
        acc = await setup_account(s)
        await repo.add_rule(s, 1, "description", "сільпо", "Інше")
        tx, _ = await ingest_item(s, acc, make_item())
        assert tx.category == "Інше"


async def test_jar_topup_excluded(session_factory):
    async with session_factory() as s:
        acc = await setup_account(s)
        tx, _ = await ingest_item(s, acc, make_item(id="j", mcc=4829, originalMcc=4829,
                                                    description="На банку «Відпустка»"))
        assert tx.category == "Відкладено" and tx.excluded is True


async def test_concurrent_insert_of_same_id_is_treated_as_update(session_factory):
    async with session_factory() as s1:
        acc = await setup_account(s1)
        await s1.commit()
    async with session_factory() as s2:
        acc2 = await s2.get(Account, "acc_black")
        real_get = s2.get
        calls = {"n": 0}

        async def stale_get(model, ident, **kw):      # s2 перевірив «немає» до коміту s1
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            return await real_get(model, ident, **kw)

        async with session_factory() as s1:
            acc1 = await s1.get(Account, "acc_black")
            await ingest_item(s1, acc1, make_item())
            await s1.commit()
        s2.get = stale_get
        tx, created = await ingest_item(s2, acc2, make_item(amount=-30_000))
        await s2.commit()
        assert created is False and tx.amount == -30_000


async def test_rule_matched_transaction_is_marked(session_factory):
    async with session_factory() as s:
        acc = await setup_account(s)
        await repo.add_rule(s, 1, "description", "photocenter", "Розваги")
        tx, _ = await ingest_item(s, acc, make_item(id="r1", description="PHOTOCENTER", mcc=7221, originalMcc=7221))
        other, _ = await ingest_item(s, acc, make_item(id="r2"))
        assert (tx.category, tx.mark) == ("Розваги", "rule")
        assert other.mark is None
