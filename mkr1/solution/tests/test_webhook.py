import asyncio

from aiohttp.test_utils import TestClient, TestServer

from budget_bot.db import repo
from budget_bot.events import handle_webhook_event
from budget_bot.mono.webhook import build_webhook_app
from tests.factories import client_info, make_item


def make_app(events):
    async def is_known(secret):
        return secret == "good"

    async def on_event(secret, account, item):
        events.append((secret, account, item["id"]))

    return build_webhook_app(is_known, on_event)


async def test_get_validation_returns_200():
    async with TestClient(TestServer(make_app([]))) as client:
        resp = await client.get("/mono/good")
        assert resp.status == 200


async def test_unknown_secret_404():
    async with TestClient(TestServer(make_app([]))) as client:
        assert (await client.get("/mono/bad")).status == 404
        assert (await client.post("/mono/bad", json={})).status == 404


async def test_valid_event_dispatched():
    events = []
    async with TestClient(TestServer(make_app(events))) as client:
        payload = {"type": "StatementItem", "data": {"account": "acc_black", "statementItem": make_item()}}
        resp = await client.post("/mono/good", json=payload)
        assert resp.status == 200
        await asyncio.sleep(0.05)
    assert events == [("good", "acc_black", "tx1")]


async def test_garbage_still_200_and_ignored():
    events = []
    async with TestClient(TestServer(make_app(events))) as client:
        assert (await client.post("/mono/good", data=b"not json")).status == 200
        assert (await client.post("/mono/good", json={"type": "Other"})).status == 200
        assert (await client.post("/mono/good", json={"type": "StatementItem", "data": {}})).status == 200
        await asyncio.sleep(0.05)
    assert events == []


async def seeded(session_factory):
    async with session_factory() as s:
        user = await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        return user.webhook_secret


async def test_handle_event_notifies_new_expense_once(session_factory):
    secret = await seeded(session_factory)
    sent = []

    async def notify(user, tx):
        sent.append((user.id, tx.id))

    await handle_webhook_event(session_factory, notify, secret, "acc_black", make_item())
    await handle_webhook_event(session_factory, notify, secret, "acc_black", make_item())
    assert sent == [(1, "tx1")]


async def test_handle_event_skips_untracked_and_unknown(session_factory):
    secret = await seeded(session_factory)
    sent = []

    async def notify(user, tx):
        sent.append(tx.id)

    await handle_webhook_event(session_factory, notify, secret, "acc_usd", make_item(id="u"))
    await handle_webhook_event(session_factory, notify, secret, "nope", make_item(id="n"))
    await handle_webhook_event(session_factory, notify, "wrong", "acc_black", make_item(id="w"))
    assert sent == []


async def test_handle_event_no_notify_for_income(session_factory):
    secret = await seeded(session_factory)
    sent = []

    async def notify(user, tx):
        sent.append(tx.id)

    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="sal", amount=3_000_000, mcc=4829, originalMcc=4829,
                                         description="Зарплата"))
    assert sent == []


async def test_webhook_updates_account_balance(session_factory):
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.save_mono_connection(s, u, "enc", "c")
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        secret = u.webhook_secret

    async def notify(user, tx):
        pass

    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(balance=777_000, time=int(__import__("time").time()) + 5))
    async with session_factory() as s:
        assert (await s.get(Account, "acc_black")).balance == 777_000


async def test_usd_account_ingested_without_notification_but_after_ingest_runs(session_factory):
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.save_mono_connection(s, u, "enc", "c")
        await repo.upsert_accounts(s, 1, client_info())
        (await s.get(Account, "acc_usd")).tracked = True
        await s.commit()
        secret = u.webhook_secret
    sent, hooked = [], []

    async def notify(user, tx):
        sent.append(tx.id)

    async def after(user, account, tx):
        hooked.append((account.id, tx.id))

    await handle_webhook_event(session_factory, notify, secret, "acc_usd",
                               make_item(id="usd1", amount=-10_000, currencyCode=840), after_ingest=after)
    assert sent == [] and hooked == [("acc_usd", "usd1")]


async def test_older_event_does_not_overwrite_newer_balance(session_factory):
    from budget_bot.db.models import Account
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.save_mono_connection(s, u, "enc", "c")
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        secret = u.webhook_secret

    async def notify(user, tx):
        pass

    now = int(__import__("time").time())
    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="new", time=now + 20, balance=500_000))
    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="old", time=now + 10, balance=600_000))
    async with session_factory() as s:
        assert (await s.get(Account, "acc_black")).balance == 500_000


async def test_after_ingest_runs_even_if_notify_fails(session_factory):
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.save_mono_connection(s, u, "enc", "c")
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        secret = u.webhook_secret
    hooked = []

    async def notify(user, tx):
        raise RuntimeError("telegram down")

    async def after(user, account, tx):
        hooked.append(tx.id)

    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="f1"), after_ingest=after)
    assert hooked == ["f1"]
