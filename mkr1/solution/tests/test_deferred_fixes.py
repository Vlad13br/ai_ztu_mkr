from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo


from budget_bot.db import repo
from budget_bot.db.models import Transaction
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")


def test_connect_greeting_escapes_name():
    from budget_bot.bot.texts import format_connect_greeting
    assert "&lt;b&gt;" in format_connect_greeting("<b>")


def test_rule_saved_alert_fits_telegram_limit():
    from budget_bot.bot.texts import format_rule_saved
    text = format_rule_saved("X" * 500, "Кафе й ресторани", 12)
    assert len(text) <= 200 and "Кафе й ресторани" in text and "12" in text


def test_webhook_secret_masked_in_access_log():
    from budget_bot.mono.webhook import mask_path
    assert mask_path("/mono/AbCdEf123456789") == "/mono/***"
    assert mask_path("/health") == "/health"


async def test_probe_client_does_not_replace_cached_one():
    from budget_bot.mono.client import MonoClients
    clients = MonoClients()
    good = clients.get(1, "good-token")
    probe = clients.probe("bad-token")
    assert probe is not good and clients.get(1, "good-token") is good
    clients.adopt(1, "new-token", probe)
    assert clients.get(1, "new-token") is probe


async def test_revoked_token_notifies_user_once_a_day(session_factory, monkeypatch):
    from budget_bot import scheduler
    from budget_bot.mono.client import MonoAuthError
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.save_mono_connection(s, u, "enc", "c")
        await s.commit()
    sent = []

    class Client:
        async def client_info(self):
            raise MonoAuthError(403, "Unknown 'X-Token'")

    async def send(chat_id, text, **kw):
        sent.append(text)

    ctx = SimpleNamespace(session_factory=session_factory, client_for=lambda user: Client(),
                          webhook_url=lambda user: "https://x/mono/s", bot=SimpleNamespace(send_message=send),
                          settings=SimpleNamespace(history_months=6), tz=KYIV)
    await scheduler.daily_maintenance(ctx)
    await scheduler.daily_maintenance(ctx)
    assert len(sent) == 1 and "/connect" in sent[0]


def test_report_notes_partial_oldest_month():
    from budget_bot.bot.texts import format_report
    from budget_bot.domain.analytics import build_report, TxRow
    report = build_report(2026, 4, [TxRow(0, -10_000, "Продукти", "X", 0)], [])
    assert "з 15 квітня" in format_report(report, data_from=date(2026, 4, 15))
    assert "Дані є лише" not in format_report(report, data_from=date(2026, 3, 1))


async def test_question_failure_does_not_block_limit_alert(session_factory, monkeypatch):
    from budget_bot import alerts
    from budget_bot.db.models import Account
    now = datetime(2026, 10, 20, 12, tzinfo=KYIV)
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.payday = 5
        await repo.upsert_accounts(s, 1, client_info())
        await repo.set_limit(s, 1, "Кафе й ресторани", 300_000)
        t = Transaction(id="x", account_id="acc_black", time=int(now.timestamp()) - 60, amount=-330_000,
                        operation_amount=-330_000, currency_code=980, balance=0, mcc=5812, original_mcc=5812,
                        hold=False, cashback=0, commission=0, description="Кафе", category="Кафе й ресторани",
                        excluded=False)
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")

    async def boom(*a, **kw):
        raise RuntimeError("question failed")
    monkeypatch.setattr(alerts, "question_for", boom)
    sent = []

    async def send(chat_id, text, **kw):
        sent.append(text)

    class Rates:
        async def get(self):
            return 40.0
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, bot=SimpleNamespace(send_message=send),
                          rates=Rates())
    await alerts.make_after_ingest(ctx, now=lambda: now)(u, acc, t)
    assert any("ліміт" in m for m in sent)


def test_week_bounds_are_calendar_days_across_dst():
    from budget_bot.bot.control import week_bounds
    now = datetime(2026, 11, 1, 20, tzinfo=KYIV)   # після переходу на зимовий час 25.10
    prev_start, week_start, end = week_bounds(now)
    assert datetime.fromtimestamp(week_start, KYIV) == datetime(2026, 10, 25, 20, tzinfo=KYIV)
    assert datetime.fromtimestamp(prev_start, KYIV) == datetime(2026, 10, 18, 20, tzinfo=KYIV)
    assert end == int(now.timestamp())


async def test_set_tx_category_checks_owner(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add(Transaction(id="o", account_id="acc_black", time=1, amount=-100, operation_amount=-100,
                          currency_code=980, balance=0, mcc=0, original_mcc=0, hold=False, cashback=0,
                          commission=0, description="X", category="Інше", excluded=False))
        await s.commit()
        assert await repo.set_tx_category(s, "o", "Кафе й ресторани", user_id=2) is None
        assert (await repo.set_tx_category(s, "o", "Кафе й ресторани", user_id=1)).category == "Кафе й ресторани"


async def test_ai_and_rate_clients_close():
    from budget_bot.ai.client import OpenAIClient
    from budget_bot.mono.rates import UsdRate
    await OpenAIClient([]).aclose()
    await UsdRate().aclose()
