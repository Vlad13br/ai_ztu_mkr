import json

from budget_bot.agent.loop import run_agent
from budget_bot.agent.loop import log_run
from budget_bot.agent.tools import TOOL_SCHEMAS, ToolBox
from budget_bot.coach import SYSTEM
from budget_bot.ai.client import AIError
from budget_bot.db import repo
from tests.agent_fakes import ScriptedAI, final, tool_call
from tests.test_coach_handlers import NOW, make_ctx


async def _box(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    return ctx, ToolBox(ctx, 1, NOW)


async def test_agent_calls_tool_then_answers(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}),
                     final("Продукти: 500 грн.")])
    run = await run_agent(ai, SYSTEM, "ask", "скільки на продукти?", box, deadline=30)
    assert run.text == "Продукти: 500 грн." and run.steps[0]["tool"] == "spend_summary"
    assert ai.messages[-1][-1]["role"] == "tool"
    assert run.tokens_in == 20 and run.cost_micro_usd == 14 and run.model == "fake" and run.error is None
    assert ai.messages[0][0]["role"] == "system" and "ask" in ai.messages[0][0]["content"]


async def test_hallucinated_number_is_rejected(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    run = await run_agent(ScriptedAI([final("Ти витратив 9 999 грн")]), SYSTEM, "ask", "скільки?", box, deadline=30)
    assert run.text is None and run.error.startswith("guard")


async def test_extra_allowed_and_user_numbers(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    run = await run_agent(ScriptedAI([final("Це 9 999 грн, а не 3000")]), SYSTEM, "ask", "а якщо 3000?", box,
                          deadline=30, extra_allowed={9999.0})
    assert run.error is None


async def test_endless_tool_calls_force_final(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([tool_call("top", {"period": "last_30d", "by": "shop"})] * 6 + [final("Готово.")])
    run = await run_agent(ai, SYSTEM, "ask", "що?", box, deadline=30)
    # останній крок: інструменти лишаються в запиті (історія з tool_calls валідна), але викликати їх не можна
    assert run.text == "Готово." and len(run.steps) == 6
    assert ai.calls[-1]["tools"] == TOOL_SCHEMAS and ai.calls[-1]["tool_choice"] == "none"
    assert ai.calls[0]["tools"] == TOOL_SCHEMAS and ai.calls[0]["tool_choice"] == "auto"


async def test_ai_error_and_empty(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    run = await run_agent(ScriptedAI([AIError("boom")]), SYSTEM, "ask", "?", box, deadline=30)
    assert run.text is None and run.error == "ai:boom"
    run = await run_agent(ScriptedAI([final("  ")]), SYSTEM, "ask", "?", box, deadline=30)
    assert run.text is None and run.error == "empty"


async def test_provider_extras_are_stripped(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    first = tool_call("budget_status", {})
    first.message["reasoning_content"] = "думаю"
    ai = ScriptedAI([first, final("ок")])
    await run_agent(ai, SYSTEM, "ask", "?", box, deadline=30)
    assistant = ai.messages[1][2]
    assert set(assistant) <= {"role", "content", "tool_calls"}


async def test_run_is_logged(session_factory, monkeypatch):
    ctx, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}), final("500 грн")])
    run = await run_agent(ai, SYSTEM, "ask", "q", box, deadline=30)
    await log_run(ctx, 1, "agent_ask", "q", run, 1)
    async with session_factory() as s:
        log = (await repo.recent_ai_logs(s, 1))[0]
    assert log.purpose == "agent_ask" and json.loads(log.request)["steps"][0]["tool"] == "spend_summary"
    assert log.ok and log.tokens_in == 20 and log.response == "500 грн"


async def test_multiple_tool_calls_in_one_turn(session_factory, monkeypatch):
    from budget_bot.ai.client import ChatResult
    _, box = await _box(session_factory, monkeypatch)
    two = tool_call("budget_status", {}, "a")
    two.message["tool_calls"].append(tool_call("leads", {}, "b").message["tool_calls"][0])
    ai = ScriptedAI([two, final("ок")])
    run = await run_agent(ai, SYSTEM, "ask", "?", box, deadline=30)
    tools = [m for m in ai.messages[1] if m["role"] == "tool"]
    assert [t["tool_call_id"] for t in tools] == ["a", "b"] and len(run.steps) == 2


async def test_timeout(session_factory, monkeypatch):
    import asyncio
    _, box = await _box(session_factory, monkeypatch)

    class Slow:
        async def chat(self, *a, **k):
            await asyncio.sleep(5)
    run = await run_agent(Slow(), SYSTEM, "ask", "?", box, deadline=0.05)
    assert run.text is None and run.error == "ai:timeout"


async def test_forced_final_with_tool_calls_is_steps_error(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    last = tool_call("budget_status", {})
    last.message["content"] = "щось"
    ai = ScriptedAI([tool_call("budget_status", {})] * 6 + [last])
    run = await run_agent(ai, SYSTEM, "ask", "?", box, deadline=30)
    assert run.error == "steps" and run.text is None and run.rejected == "щось"


async def test_guard_failure_logs_rejected_text(session_factory, monkeypatch):
    ctx, box = await _box(session_factory, monkeypatch)
    run = await run_agent(ScriptedAI([final("Ти витратив 9 999 грн")]), SYSTEM, "ask", "?", box, deadline=30)
    await log_run(ctx, 1, "agent_ask", "?", run, 1)
    async with session_factory() as s:
        log = (await repo.recent_ai_logs(s, 1))[0]
    assert log.response.startswith("guard:9999 | ") and "9 999" in log.response and not log.ok


async def test_first_choice_applies_only_to_first_step(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d"}), final("Готово.")])
    await run_agent(ai, SYSTEM, "tips", "x", box, deadline=30, first_choice="required")
    assert [c["tool_choice"] for c in ai.calls] == ["required", "auto"]


async def test_default_first_choice_is_auto(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([final("Готово.")])
    await run_agent(ai, SYSTEM, "ask", "x", box, deadline=30)
    assert ai.calls[0]["tool_choice"] == "auto"


async def test_markdown_bold_is_stripped(session_factory, monkeypatch):
    _, box = await _box(session_factory, monkeypatch)
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}),
                     final("Найбільше — **Продукти**: 500 грн за 30 днів.")])
    run = await run_agent(ai, SYSTEM, "ask", "на що найбільше?", box, deadline=30)
    assert run.text == "Найбільше — Продукти: 500 грн за 30 днів."
