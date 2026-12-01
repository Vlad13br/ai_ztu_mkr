from types import SimpleNamespace

from budget_bot.bot import control
from tests.agent_fakes import ScriptedAI, final, tool_call
from tests.test_coach_handlers import Msg, make_ctx


async def ask(session_factory, monkeypatch, ai, question):
    msg = Msg()
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    await control.cmd_ask(msg, SimpleNamespace(args=question), ctx)
    return msg, ctx


async def test_ask_free_question_uses_agent_tools(session_factory, monkeypatch):
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}),
                     final("На продукти пішло 500 грн.")])
    msg, _ = await ask(session_factory, monkeypatch, ai, "скільки я витратив на продукти?")
    assert msg.answers == ["💬 На продукти пішло 500 грн."]


async def test_ask_falls_back_on_hallucination(session_factory, monkeypatch):
    ai = ScriptedAI([final("Ти витратив 77 777 грн")])
    msg, _ = await ask(session_factory, monkeypatch, ai, "скільки я витратив?")
    assert "💬" not in msg.answers[0] and "77 777" not in msg.answers[0]


async def test_ask_with_amount_keeps_code_verdict(session_factory, monkeypatch):
    ai = ScriptedAI([final("Бо до зарплати лишиться мало.")])
    msg, _ = await ask(session_factory, monkeypatch, ai, "чи можу купити навушники за 3000?")
    assert "Вердикт:" in msg.answers[0] and "💬 Бо до зарплати" in msg.answers[0]


async def test_ask_agent_text_is_escaped_and_logged(session_factory, monkeypatch):
    from sqlalchemy import select
    from budget_bot.db.models import AiLog
    ai = ScriptedAI([final("Менше <b>кави</b>")])
    msg, _ = await ask(session_factory, monkeypatch, ai, "як заощадити?")
    assert "&lt;b&gt;" in msg.answers[0]
    async with session_factory() as s:
        assert [r.purpose for r in (await s.execute(select(AiLog))).scalars()] == ["agent_ask"]


async def test_ask_agent_error_uses_template(session_factory, monkeypatch):
    msg, _ = await ask(session_factory, monkeypatch, ScriptedAI([]), "чи можу купити навушники за 3000?")
    assert "Вердикт:" in msg.answers[0] and "💬" not in msg.answers[0]


async def test_ask_scrubs_card_number_before_ai_and_log(session_factory, monkeypatch):
    from sqlalchemy import select
    from budget_bot.db.models import AiLog
    ai = ScriptedAI([final("Ок")])
    await ask(session_factory, monkeypatch, ai, "що по картці 4441 1111 2222 3333 і +380 67 123 45 67?")
    sent = str(ai.messages)
    assert "4441" not in sent and "2222" not in sent and "123 45 67" not in sent and "[номер]" in sent
    async with session_factory() as s:
        req = (await s.execute(select(AiLog.request))).scalar_one()
    assert "4441" not in req and "123 45 67" not in req


async def test_ask_unexpected_exception_falls_back(session_factory, monkeypatch):
    msg, _ = await ask(session_factory, monkeypatch, ScriptedAI([RuntimeError("boom")]),
                       "чи можу купити навушники за 3000?")
    assert "Вердикт:" in msg.answers[0] and "💬" not in msg.answers[0]


async def test_ask_ai_disabled_uses_template(session_factory, monkeypatch):
    ai = ScriptedAI([final("не має бути")])
    ai.enabled = False
    msg, _ = await ask(session_factory, monkeypatch, ai, "чи можу купити навушники за 3000?")
    assert "Вердикт:" in msg.answers[0] and "💬" not in msg.answers[0] and ai.messages == []


async def test_ask_log_failure_still_answers(session_factory, monkeypatch):
    async def boom(*a, **kw):
        raise RuntimeError("db")
    monkeypatch.setattr(control, "log_run", boom)
    msg, _ = await ask(session_factory, monkeypatch, ScriptedAI([final("Відповідь")]), "як заощадити?")
    assert msg.answers == ["💬 Відповідь"]


async def test_ask_price_question_fallback(session_factory, monkeypatch):
    msg, _ = await ask(session_factory, monkeypatch, ScriptedAI([]),
                       "хочу купить взуття на зиму за який ліміт можна шукать?")
    assert "Скільки віддати за покупку" in msg.answers[0] and "💬" not in msg.answers[0]


async def test_budget_status_tool_returns_run_out_warning(session_factory, monkeypatch):
    from dataclasses import replace
    from budget_bot.agent import tools
    from budget_bot.agent.tools import ToolBox
    from budget_bot.domain.forecast import Forecast
    from budget_bot.domain.habits import HabitForecast
    from tests.test_coach_handlers import NOW
    ctx = await make_ctx(session_factory, monkeypatch, ScriptedAI([]))
    real = tools.budget_snapshot

    async def snapshot(*a, **kw):
        return replace(await real(*a, **kw), forecast=Forecast(pace=158_000, projected_left=-900_000, run_out=NOW.date()),
                       habit=HabitForecast(100_000, 158_000, 4_000_000, 900_000, (), True))
    monkeypatch.setattr(tools, "budget_snapshot", snapshot)
    out = await ToolBox(ctx, 1, NOW).call("budget_status", "{}")
    assert "попередження" in out and "не вистачить ~9000 грн" in out["попередження"]


async def test_keep_typing_sends_repeatedly_and_cancels():
    import asyncio
    sent = []

    async def action(chat_id, kind):
        sent.append(kind)
    msg = SimpleNamespace(chat=SimpleNamespace(id=1), bot=SimpleNamespace(send_chat_action=action))
    task = asyncio.create_task(control._keep_typing(msg, 0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(sent) >= 2 and task.cancelled()
