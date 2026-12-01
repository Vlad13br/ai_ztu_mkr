import json
from types import SimpleNamespace

import httpx
import pytest
import respx

from budget_bot.ai.client import AIError, AIResult, OpenAIClient, Provider, cost_micro_usd
from budget_bot.coach import coach_text
from budget_bot.db import repo

OPENAI = "https://api.openai.com/v1/chat/completions"
VOID = "https://api.voidai.app/v1/chat/completions"


def ok(text="Порада"):
    return httpx.Response(200, json={"choices": [{"message": {"content": f" {text} "}}],
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


def openai(key, model="gpt-4o-mini"):
    return Provider("https://api.openai.com/v1", key, model)


@respx.mock
async def test_rotates_to_next_key_and_remembers_it():
    route = respx.post(OPENAI)
    route.side_effect = [httpx.Response(429, json={"error": {"code": "insufficient_quota"}}), ok(), ok()]
    client = OpenAIClient([openai("k1"), openai("k2"), openai("k3")])
    r = await client.complete("sys", "user")
    assert (r.text, r.key_index, r.tokens_in, r.tokens_out, r.model) == ("Порада", 1, 100, 20, "gpt-4o-mini")
    await client.complete("sys", "user")
    auth = [c.request.headers["Authorization"] for c in route.calls]
    assert auth == ["Bearer k1", "Bearer k2", "Bearer k2"]
    body = json.loads(route.calls[0].request.content)
    assert body["model"] == "gpt-4o-mini" and body["messages"][0]["role"] == "system"


@respx.mock
async def test_falls_back_across_providers_with_their_models():
    void = respx.post(VOID).mock(return_value=httpx.Response(500, json={}))
    oa = respx.post(OPENAI).mock(return_value=ok())
    client = OpenAIClient([Provider("https://api.voidai.app/v1/", "v", "claude-sonnet-4-6"), openai("k1")])
    r = await client.complete("s", "u")
    assert r.model == "gpt-4o-mini" and r.key_index == 1
    assert json.loads(void.calls[0].request.content)["model"] == "claude-sonnet-4-6"
    assert oa.call_count == 1


@respx.mock
async def test_network_error_tries_next_key():
    respx.post(OPENAI).side_effect = [httpx.ConnectError("x"), ok()]
    assert (await OpenAIClient([openai("k1"), openai("k2")]).complete("s", "u")).key_index == 1


@respx.mock
async def test_all_keys_fail_raises():
    respx.post(OPENAI).mock(return_value=httpx.Response(401, json={}))
    with pytest.raises(AIError):
        await OpenAIClient([openai("k1"), openai("k2")]).complete("s", "u")


@respx.mock
async def test_bad_request_does_not_burn_other_keys():
    route = respx.post(OPENAI).mock(return_value=httpx.Response(400, json={}))
    with pytest.raises(AIError):
        await OpenAIClient([openai("k1"), openai("k2")]).complete("s", "u")
    assert route.call_count == 1


async def test_no_keys_is_disabled():
    client = OpenAIClient([])
    assert client.enabled is False
    with pytest.raises(AIError):
        await client.complete("s", "u")


def test_cost():
    assert cost_micro_usd("gpt-4o-mini", 1_000_000, 0) == 150_000
    assert cost_micro_usd("gpt-4o-mini", 100, 20) == 27
    assert cost_micro_usd("unknown", 100, 20) == 0


def test_settings_build_provider_chain(monkeypatch):
    from budget_bot.config import Settings
    monkeypatch.setenv("BOT_TOKEN", "x")
    monkeypatch.setenv("FERNET_KEY", "y")
    monkeypatch.setenv("AI_PROVIDERS", '[{"base_url":"https://api.voidai.app/v1","key":"v","model":"m"}]')
    monkeypatch.setenv("OPENAI_API_KEYS", '["k1"]')
    chain = Settings(_env_file=None).ai_chain()
    assert [(p.base_url, p.key, p.model) for p in chain] == [
        ("https://api.voidai.app/v1", "v", "m"), ("https://api.openai.com/v1", "k1", "gpt-5.6-luna")]


class FakeAI:
    def __init__(self, result=None, error=None, enabled=True):
        self.result, self.error, self.enabled, self.calls = result, error, enabled, []

    async def complete(self, system, user, max_tokens=350):
        self.calls.append(user)
        if self.error:
            raise self.error
        return self.result


async def setup(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await s.commit()


async def test_coach_text_logs_success(session_factory):
    await setup(session_factory)
    ai = FakeAI(AIResult("Менше кави", 100, 20, 0, "gpt-4o-mini"))
    ctx = SimpleNamespace(ai=ai, session_factory=session_factory)
    text = await coach_text(ctx, 1, "weekly", {"сума_грн": 500}, "fallback", now_ts=10)
    assert text == "Менше кави"
    assert '"сума_грн": 500' in ai.calls[0]
    async with session_factory() as s:
        [log] = await repo.recent_ai_logs(s, 1)
        assert log.ok and log.purpose == "weekly" and log.cost_micro_usd == 27 and '"сума_грн": 500' in log.request
        assert "gpt-4o-mini" in log.response


async def test_coach_text_falls_back_and_logs_error(session_factory):
    await setup(session_factory)
    ctx = SimpleNamespace(ai=FakeAI(error=AIError("429")), session_factory=session_factory)
    assert await coach_text(ctx, 1, "weekly", {}, "<b>шаблон</b>", now_ts=10) == "<b>шаблон</b>"
    async with session_factory() as s:
        [log] = await repo.recent_ai_logs(s, 1)
        assert log.ok is False and log.response == "429"


async def test_coach_text_disabled_uses_fallback_without_log(session_factory):
    await setup(session_factory)
    ctx = SimpleNamespace(ai=FakeAI(enabled=False), session_factory=session_factory)
    assert await coach_text(ctx, 1, "weekly", {}, "шаблон") == "шаблон"
    async with session_factory() as s:
        assert await repo.recent_ai_logs(s, 1) == []


async def test_coach_text_escapes_ai_output(session_factory):
    await setup(session_factory)
    ctx = SimpleNamespace(ai=FakeAI(AIResult("Ти молодець <3 <b>", 1, 1, 0, "m")), session_factory=session_factory)
    assert await coach_text(ctx, 1, "weekly", {}, "x") == "Ти молодець &lt;3 &lt;b&gt;"


@respx.mock
async def test_bad_request_from_one_provider_falls_through_to_another():
    respx.post(VOID).mock(return_value=httpx.Response(404, json={}))
    respx.post(OPENAI).mock(return_value=ok())
    client = OpenAIClient([Provider("https://api.voidai.app/v1", "v", "claude-sonnet-4-6"), openai("k1")])
    assert (await client.complete("s", "u")).model == "gpt-4o-mini"


@respx.mock
async def test_malformed_or_empty_200_tries_next():
    respx.post(VOID).mock(return_value=httpx.Response(200, json=["weird"]))
    respx.post(OPENAI).side_effect = [ok(""), ok("Добре")]
    client = OpenAIClient([Provider("https://api.voidai.app/v1", "v", "m"), openai("k1"), openai("k2")])
    assert (await client.complete("s", "u")).text == "Добре"


async def test_total_deadline():
    import asyncio

    class SlowHttp:
        async def post(self, *a, **kw):
            await asyncio.sleep(5)

    client = OpenAIClient([openai("k1"), openai("k2")], http=SlowHttp(), deadline=0.05)
    with pytest.raises(AIError):
        await client.complete("s", "u")


async def test_coach_text_survives_unexpected_errors(session_factory):
    await setup(session_factory)
    ctx = SimpleNamespace(ai=FakeAI(error=RuntimeError("boom")), session_factory=session_factory)
    assert await coach_text(ctx, 1, "weekly", {}, "шаблон", now_ts=10) == "шаблон"


@respx.mock
async def test_reasoning_models_get_completion_tokens_and_no_temperature():
    route = respx.post(OPENAI).mock(return_value=ok())
    await OpenAIClient([openai("k1", "gpt-5-mini")]).complete("s", "u", max_tokens=350)
    body = json.loads(route.calls[0].request.content)
    assert "max_tokens" not in body and "temperature" not in body and body["max_completion_tokens"] >= 2000
    assert body["reasoning_effort"] == "low"     # інакше gpt-5 думає довше за таймаут розбору


@respx.mock
async def test_new_reasoning_models_with_tools_disable_reasoning():
    route = respx.post(OPENAI).mock(return_value=ok())
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}]
    await OpenAIClient([openai("k1", "gpt-5.6-luna")]).chat([{"role": "user", "content": "u"}], tools=tools)
    await OpenAIClient([openai("k1", "gpt-5.6-luna")]).complete("s", "u")
    await OpenAIClient([openai("k1", "gpt-5-mini")]).chat([{"role": "user", "content": "u"}], tools=tools)
    efforts = [json.loads(c.request.content)["reasoning_effort"] for c in route.calls]
    assert efforts == ["none", "low", "low"]     # інакше 400 «Function tools with reasoning_effort are not supported»


def test_cost_gpt_41():
    assert cost_micro_usd("gpt-4.1", 1_000_000, 1_000_000) == 10_000_000


async def test_coach_text_strips_fact_key_names(session_factory):
    await setup(session_factory)
    raw = "• Продукти: економія — 3 118 грн (економія_до_середнього_грн). Ліміт «ціль_на_тиждень_грн» 1 462 грн."
    ctx = SimpleNamespace(ai=FakeAI(AIResult(raw, 1, 1, 0, "gpt-4.1")), session_factory=session_factory)
    text = await coach_text(ctx, 1, "weekly", {}, "x")
    assert "_грн" not in text and "3 118 грн" in text and "1 462 грн" in text


def test_prompt_forbids_field_names():
    from budget_bot.coach import SYSTEM
    assert "назви полів" in SYSTEM


@respx.mock
async def test_chat_returns_tool_calls_and_sends_tools():
    call = {"id": "c1", "type": "function", "function": {"name": "top", "arguments": "{\"by\":\"shop\"}"}}
    route = respx.post(OPENAI).mock(return_value=httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10}}))
    r = await OpenAIClient([openai("k1", "gpt-4.1")]).chat(
        [{"role": "user", "content": "q"}], tools=[{"type": "function", "function": {"name": "top", "parameters": {}}}])
    assert r.message["tool_calls"][0]["function"]["name"] == "top"
    body = json.loads(route.calls[0].request.content)
    assert body["tools"][0]["function"]["name"] == "top" and body["tool_choice"] == "auto"
    assert r.cost_micro_usd == cost_micro_usd("gpt-4.1", 50, 10)


@respx.mock
async def test_chat_skips_provider_that_rejects_tools():
    respx.post(VOID).mock(return_value=httpx.Response(400, json={"error": "tools unsupported"}))
    respx.post(OPENAI).mock(return_value=ok("готово"))
    r = await OpenAIClient([Provider("https://api.voidai.app/v1", "v", "x"), openai("k1")]).chat(
        [{"role": "user", "content": "q"}], tools=[{"type": "function", "function": {"name": "t", "parameters": {}}}])
    assert r.message["content"].strip() == "готово" and r.key_index == 1


@respx.mock
async def test_chat_empty_message_goes_to_next_provider_and_provider_price_is_used():
    respx.post(VOID).mock(return_value=httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": None}}], "usage": {}}))
    respx.post(OPENAI).mock(return_value=ok("так"))
    p = Provider("https://api.openai.com/v1", "k", "unknown-model", price=(1.0, 2.0))
    r = await OpenAIClient([Provider("https://api.voidai.app/v1", "v", "x"), p]).chat([{"role": "user", "content": "q"}])
    assert r.message["content"].strip() == "так" and r.cost_micro_usd == 140


def test_provider_price_overrides_table():
    assert cost_micro_usd("unknown", 1_000_000, 0, price=(0.5, 1.0)) == 500_000


@respx.mock
async def test_complete_cost_uses_provider_price():
    respx.post(OPENAI).mock(return_value=ok())
    r = await OpenAIClient([Provider("https://api.openai.com/v1", "k", "gpt-4o-mini", (1.0, 2.0))]).complete("s", "u")
    assert r.cost_micro_usd == 100 * 1 + 20 * 2


async def test_coach_text_logs_provider_cost(session_factory):
    await setup(session_factory)
    ai = FakeAI(AIResult("Менше кави", 100, 20, 0, "gpt-4o-mini", cost_micro_usd=999))
    await coach_text(SimpleNamespace(ai=ai, session_factory=session_factory), 1, "weekly", {}, "x", now_ts=10)
    async with session_factory() as s:
        [log] = await repo.recent_ai_logs(s, 1)
    assert log.cost_micro_usd == 999


def test_only_used_purposes_remain():
    from budget_bot.coach import PURPOSES
    assert set(PURPOSES) == {"analysis", "weekly"}


@respx.mock
async def test_chat_can_forbid_tool_calls():
    route = respx.post(OPENAI).mock(return_value=ok("готово"))
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    await OpenAIClient([openai("k1", "gpt-4.1")]).chat([{"role": "user", "content": "q"}], tools=tools,
                                                       tool_choice="none")
    body = json.loads(route.calls[0].request.content)
    assert body["tools"] == tools and body["tool_choice"] == "none"


@respx.mock
async def test_gpt6_goes_through_responses_api_with_tools():
    """gpt-6 у /chat/completions інструментів не приймає — агент ходить через /v1/responses."""
    out = {"output": [{"type": "reasoning", "id": "rs_1"},
                      {"type": "function_call", "call_id": "c2", "name": "top", "arguments": '{"n": 3}'}],
           "usage": {"input_tokens": 1000, "output_tokens": 100}}
    route = respx.post("https://api.openai.com/v1/responses").mock(return_value=httpx.Response(200, json=out))
    tools = [{"type": "function", "function": {"name": "top", "description": "d",
                                               "parameters": {"type": "object", "properties": {}}}}]
    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"},
               {"role": "assistant", "content": None, "tool_calls": [
                   {"id": "c1", "type": "function", "function": {"name": "top", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "c1", "content": '{"x": 1}'}]
    r = await OpenAIClient([openai("k1", "gpt-6-luna")]).chat(history, tools=tools, tool_choice="required")
    body = json.loads(route.calls[0].request.content)
    assert body["input"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "q"},
                             {"type": "function_call", "call_id": "c1", "name": "top", "arguments": "{}"},
                             {"type": "function_call_output", "call_id": "c1", "output": '{"x": 1}'}]
    assert body["tools"] == [{"type": "function", "name": "top", "description": "d",
                              "parameters": {"type": "object", "properties": {}}}]
    assert body["tool_choice"] == "required" and body["store"] is False and "messages" not in body
    assert r.message["tool_calls"] == [{"id": "c2", "type": "function",
                                        "function": {"name": "top", "arguments": '{"n": 3}'}}]
    assert (r.tokens_in, r.tokens_out, r.cost_micro_usd) == (1000, 100, 150)   # $0.10/$0.50 за 1M


@respx.mock
async def test_gpt6_text_answer_from_responses():
    out = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Привіт"}]}],
           "usage": {"input_tokens": 5, "output_tokens": 2}}
    respx.post("https://api.openai.com/v1/responses").mock(return_value=httpx.Response(200, json=out))
    r = await OpenAIClient([openai("k1", "gpt-6.2-sol")]).complete("s", "u")
    assert r.text == "Привіт" and r.model == "gpt-6.2-sol"
