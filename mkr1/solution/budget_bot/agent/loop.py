"""Цикл агента: модель викликає інструменти, код рахує, guard перевіряє цифри у відповіді."""
import asyncio
import json
import time
from dataclasses import dataclass, field

from budget_bot.agent.guard import numbers_in, unsupported
from budget_bot.agent.tools import TOOL_SCHEMAS, ToolBox
from budget_bot.ai.client import AIError
from budget_bot.db import repo

MAX_STEPS = 6
RULES = ("Числа бери тільки з результатів інструментів: не рахуй і не вигадуй власних. "
         "Якщо даних немає, так і скажи.")


@dataclass
class AgentRun:
    text: str | None = None
    steps: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_micro_usd: int = 0
    model: str | None = None
    error: str | None = None
    rejected: str | None = None  # відхилений текст (для журналу)


def _clean(message: dict) -> dict:
    """Лише role/content/tool_calls: провайдерські додатки (reasoning_content тощо) не повертаємо."""
    out = {"role": "assistant", "content": message.get("content")}
    if message.get("tool_calls"):
        out["tool_calls"] = message["tool_calls"]
    return out


async def _loop(ai, messages: list[dict], box: ToolBox, run: AgentRun, deadline: float,
                max_tokens: int = 600, first_choice: str = "auto") -> dict | None:
    for step in range(MAX_STEPS + 1):
        last = step == MAX_STEPS
        # останній крок: інструменти лишаються (без них частина провайдерів відкидає історію з tool_calls),
        # але tool_choice="none" — лише фінальна відповідь; перший — "required", коли без перевірки не можна
        res = await ai.chat(messages, tools=TOOL_SCHEMAS, max_tokens=max_tokens, deadline=deadline,
                            tool_choice="none" if last else first_choice if step == 0 else "auto")
        run.tokens_in += res.tokens_in
        run.tokens_out += res.tokens_out
        run.cost_micro_usd += res.cost_micro_usd
        run.model = res.model
        msg = _clean(res.message)
        calls = msg.get("tool_calls")
        if not calls or last:
            return msg
        messages.append(msg)
        for tc in calls:
            fn = tc.get("function") or {}
            name, args = fn.get("name", ""), fn.get("arguments") or "{}"
            result = await box.call(name, args)
            run.steps.append({"tool": name, "args": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                             "content": json.dumps(result, ensure_ascii=False)})
    return None


async def run_agent(ai, system: str, task: str, user_text: str, box: ToolBox, deadline: float,
                    extra_allowed: set[float] = frozenset(), max_tokens: int = 600,
                    first_choice: str = "auto") -> AgentRun:
    run = AgentRun()
    messages = [{"role": "system", "content": f"{system}\n\n{RULES}\n\n{task}"},
                {"role": "user", "content": user_text}]
    try:
        async with asyncio.timeout(deadline):
            final = await _loop(ai, messages, box, run, deadline, max_tokens, first_choice)
    except AIError as e:
        run.error = f"ai:{e}"
        return run
    except TimeoutError:
        run.error = "ai:timeout"
        return run
    # Telegram у HTML-режимі показав би markdown-зірочки як є (деякі моделі виділяють **так**)
    text = ((final or {}).get("content") or "").replace("**", "").strip()
    if (final or {}).get("tool_calls"):
        run.error, run.rejected = "steps", text or None
        return run
    if not text:
        run.error = "empty"
        return run
    bad = unsupported(text, box.numbers | {abs(n) for n in box.numbers} | set(extra_allowed) | set(numbers_in(user_text)))
    if bad:
        run.error = "guard:" + ",".join(f"{n:g}" for n in bad)
        run.rejected = text
        return run
    run.text = text
    return run


async def log_run(ctx, user_id: int, purpose: str, user_text: str, run: AgentRun, now_ts: int) -> None:
    steps = [{"tool": s["tool"], "args": s["args"],
              "result": json.dumps(s["result"], ensure_ascii=False)[:500]} for s in run.steps]
    request = json.dumps({"input": user_text, "steps": steps}, ensure_ascii=False)
    async with ctx.session_factory() as s:
        await repo.add_ai_log(
            s, user_id=user_id, created_at=now_ts or int(time.time()), purpose=purpose, request=request,
            response=run.text if run.text is not None else (
                run.error + (f" | {run.rejected[:500]}" if run.rejected else "")), tokens_in=run.tokens_in,
            tokens_out=run.tokens_out, cost_micro_usd=run.cost_micro_usd, key_index=None, ok=run.error is None)
        await s.commit()
