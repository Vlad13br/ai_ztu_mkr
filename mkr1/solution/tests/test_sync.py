from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction
from budget_bot.mono.client import WINDOW
from budget_bot.sync import backfill, ensure_webhook, import_history
from tests.factories import client_info, make_item


class FakeClient:
    def __init__(self, items=None, webhook_url=""):
        self.items = items or []
        self.webhook_url = webhook_url
        self.statement_calls: list[tuple[str, int, int]] = []
        self.webhooks_set: list[str] = []

    async def client_info(self):
        return client_info(webHookUrl=self.webhook_url)

    async def set_webhook(self, url):
        self.webhooks_set.append(url)
        self.webhook_url = url

    async def statement_window(self, account, from_ts, to_ts):
        self.statement_calls.append((account, from_ts, to_ts))
        return [i for i in self.items if from_ts <= i["time"] < to_ts]


async def seed(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()


async def test_import_history_ingests_all_windows(session_factory):
    await seed(session_factory)
    items = [make_item(id="a", time=100), make_item(id="b", time=WINDOW + 100)]
    client = FakeClient(items)
    progress = []

    async def on_progress(done, total):
        progress.append((done, total))

    n = await import_history(session_factory, client, ["acc_black"], 0, 2 * WINDOW, on_progress)
    assert n == 2
    assert progress == [(1, 2), (2, 2)]


async def test_import_sets_last_synced_per_window(session_factory):
    await seed(session_factory)
    await import_history(session_factory, FakeClient(), ["acc_black"], 0, WINDOW + 50)
    async with session_factory() as s:
        assert (await s.get(Account, "acc_black")).last_synced_at == WINDOW + 50


async def test_import_twice_no_duplicates(session_factory):
    await seed(session_factory)
    client = FakeClient([make_item(id="a", time=100)])
    assert await import_history(session_factory, client, ["acc_black"], 0, 1000) == 1
    assert await import_history(session_factory, client, ["acc_black"], 0, 1000) == 0


async def test_backfill_starts_from_last_synced(session_factory):
    await seed(session_factory)
    now = 10 * WINDOW
    async with session_factory() as s:
        (await s.get(Account, "acc_black")).last_synced_at = now - 2 * WINDOW
        await s.commit()
    client = FakeClient()
    await backfill(session_factory, client, 1, now_ts=now)
    assert client.statement_calls[0][1] == now - 2 * WINDOW - 3600


async def test_backfill_without_history_uses_one_window(session_factory):
    await seed(session_factory)
    client = FakeClient()
    now = 10 * WINDOW
    await backfill(session_factory, client, 1, now_ts=now)
    assert client.statement_calls == [("acc_black", now - WINDOW, now)]


async def test_ensure_webhook_reregisters_when_url_differs(session_factory):
    await seed(session_factory)
    client = FakeClient(webhook_url="https://old.example/mono/s")
    assert await ensure_webhook(session_factory, client, 1, "https://new.example/mono/s") is True
    assert client.webhooks_set == ["https://new.example/mono/s"]


async def test_ensure_webhook_noop_when_same(session_factory):
    await seed(session_factory)
    client = FakeClient(webhook_url="https://x.example/mono/s")
    assert await ensure_webhook(session_factory, client, 1, "https://x.example/mono/s") is False
    assert client.webhooks_set == []


async def test_backfill_always_covers_last_window_for_hold_updates(session_factory):
    await seed(session_factory)
    now = 10 * WINDOW
    async with session_factory() as s:
        (await s.get(Account, "acc_black")).last_synced_at = now - 1000
        await s.commit()
    client = FakeClient()
    await backfill(session_factory, client, 1, now_ts=now)
    assert client.statement_calls == [("acc_black", now - WINDOW, now)]


async def test_backfill_unsynced_account_uses_initial_lookback(session_factory):
    await seed(session_factory)
    now = 10 * WINDOW
    client = FakeClient()
    await backfill(session_factory, client, 1, now_ts=now, initial_lookback=3 * WINDOW)
    assert client.statement_calls[0][1] == now - 3 * WINDOW
    assert len(client.statement_calls) == 3


async def test_import_deletes_cancelled_holds_in_window(session_factory):
    await seed(session_factory)
    client = FakeClient([make_item(id="h", time=100, hold=True), make_item(id="done", time=200)])
    await import_history(session_factory, client, ["acc_black"], 0, 1000)
    client.items = [make_item(id="done", time=200)]          # hold зник з виписки = скасовано
    await import_history(session_factory, client, ["acc_black"], 0, 1000)
    async with session_factory() as s:
        assert await s.get(Transaction, "h") is None
        assert await s.get(Transaction, "done") is not None
