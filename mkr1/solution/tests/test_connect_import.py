from types import SimpleNamespace

from budget_bot.bot.connect import run_initial_import
from budget_bot.db import repo
from budget_bot.mono.client import MonoError
from tests.factories import client_info


class FailingClient:
    async def set_webhook(self, url):
        pass

    async def statement_window(self, account, from_ts, to_ts):
        raise MonoError(500, "boom")


class Status:
    def __init__(self):
        self.texts = []

    async def edit_text(self, text, **kw):
        self.texts.append(text)


async def test_initial_import_failure_is_reported(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
    ctx = SimpleNamespace(session_factory=session_factory, client_for=lambda u: FailingClient(),
                          webhook_url=lambda u: None, settings=SimpleNamespace(history_months=1))
    status = Status()
    await run_initial_import(ctx, 1, status)
    assert "❌" in status.texts[-1]
