"""Спільні підроблені залежності для тестів агента (завдання 6–10)."""
import json

from budget_bot.ai.client import AIError, ChatResult


def _result(message: dict) -> ChatResult:
    return ChatResult(message=message, tokens_in=10, tokens_out=5, key_index=0, model="fake", cost_micro_usd=7)


def tool_call(name: str, args: dict, call_id: str = "call_1") -> ChatResult:
    return _result({"role": "assistant", "content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})


def final(text: str) -> ChatResult:
    return _result({"role": "assistant", "content": text})


class ScriptedAI:
    """Повертає заздалегідь задані ChatResult по черзі; Exception у черзі піднімається."""

    enabled = True

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.messages: list[list[dict]] = []
        self.calls: list[dict] = []

    async def chat(self, messages, tools=None, max_tokens=600, deadline=None, tool_choice="auto"):
        self.messages.append(list(messages))
        self.calls.append({"tools": tools, "max_tokens": max_tokens, "deadline": deadline,
                           "tool_choice": tool_choice})
        if not self.script:
            raise AIError("script exhausted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
