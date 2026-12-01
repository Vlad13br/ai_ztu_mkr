"""/week і недільний огляд не перевищують ліміт Telegram: довгий текст іде кількома повідомленнями."""
from types import SimpleNamespace

from budget_bot import scheduler
from budget_bot.bot import control
from budget_bot.bot.texts import TELEGRAM_LIMIT
from tests.test_coach_handlers import Msg

LONG = "\n".join(f"рядок {i} " + "х" * 80 for i in range(120))   # ~10 000 символів


async def _long_week(ctx, user_id):
    return LONG


async def _no_chart(ctx, user_id):
    return None


async def test_cmd_week_splits_long_text(monkeypatch):
    monkeypatch.setattr(control, "weekly_text", _long_week)
    monkeypatch.setattr(control, "limits_chart", _no_chart)
    msg = Msg()
    await control.cmd_week(msg, SimpleNamespace())
    assert len(msg.answers) > 1 and all(len(a) <= TELEGRAM_LIMIT for a in msg.answers)
    assert "\n".join(msg.answers) == LONG


async def test_weekly_review_splits_long_text(monkeypatch):
    sent = []

    async def send_message(uid, text, **kw):
        sent.append(text)

    async def users(s):
        return [SimpleNamespace(id=1)]

    class Session:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(scheduler, "weekly_text", _long_week)
    monkeypatch.setattr(scheduler, "limits_chart", _no_chart)
    monkeypatch.setattr(scheduler.repo, "connected_users", users)
    ctx = SimpleNamespace(session_factory=Session, bot=SimpleNamespace(send_message=send_message))
    await scheduler.weekly_review(ctx)
    assert len(sent) > 1 and all(len(t) <= TELEGRAM_LIMIT for t in sent)
    assert "\n".join(sent) == LONG
