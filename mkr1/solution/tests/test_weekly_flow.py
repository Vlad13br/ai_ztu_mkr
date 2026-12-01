from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.bot import control
from budget_bot.db import repo
from budget_bot.db.models import Transaction
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")


class Rates:
    async def get(self):
        return 40.0


class NoAI:
    enabled, model = False, "gpt-4o-mini"


async def test_weekly_text_without_ai(session_factory, monkeypatch):
    now = datetime(2026, 10, 18, 20, tzinfo=KYIV)
    monkeypatch.setattr(control, "_now", lambda ctx: now)
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        for i in range(5):
            s.add(Transaction(id=f"g{i}", account_id="acc_black", time=int(datetime(2026, 10, 13 + i, 12, tzinfo=KYIV).timestamp()),
                              amount=-15_000, operation_amount=-15_000, currency_code=980, balance=0, mcc=5411,
                              original_mcc=5411, hold=False, cashback=0, commission=0, description="Гурман",
                              category="Продукти", excluded=False))
        await s.commit()
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=NoAI(), rates=Rates())
    text = await control.weekly_text(ctx, 1)
    assert "750 грн" in text and "Гурман" in text and "💡" in text
