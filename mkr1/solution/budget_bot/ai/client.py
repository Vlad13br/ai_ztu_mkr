import asyncio
import re
from dataclasses import dataclass

import httpx

OPENAI_BASE_URL = "https://api.openai.com/v1"
RETRY_NEXT = {401, 403, 429, 500, 502, 503, 504}
# ціна за 1M токенів, USD: (вхід, вихід); для невідомих моделей (напр. через посередника) — 0
PRICES = {"gpt-4o-mini": (0.15, 0.60), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00),
          "gpt-4o": (2.50, 10.00), "gpt-5-mini": (0.25, 2.00), "gpt-5": (1.25, 10.00),
          # ціни на листопад 2026 (сторінки цін OpenAI та агрегаторів)
          "gpt-5-nano": (0.05, 0.40), "gpt-5.4": (2.50, 15.00), "gpt-5.4-mini": (0.75, 4.50),
          "gpt-5.4-nano": (0.20, 1.25), "gpt-5.5": (5.00, 30.00), "gpt-5.6-terra": (2.00, 12.00),
          "gpt-5.6-luna": (0.20, 1.20),
          "gpt-6-luna": (0.10, 0.50), "gpt-6.1-terra": (1.00, 5.00), "gpt-6-sol": (2.00, 10.00),
          "gpt-6.1-sol": (2.00, 10.00), "gpt-6.2-sol": (2.00, 10.00), "gpt-6-astra": (10.00, 50.00)}
# «думаючі» моделі: інший параметр ліміту, без temperature, токени на роздуми
REASONING_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")
# gpt-6 у /chat/completions не приймають інструменти взагалі (ні з роздумами, ні з «none») — лише /v1/responses
RESPONSES_PREFIXES = ("gpt-6",)
REASONING_MIN_TOKENS = 2000
# розбір фактів не потребує глибоких роздумів: «low» у рази швидше (і дешевше), ніж типове «medium»
REASONING_EFFORT = "low"
# gpt-5.1+ у /chat/completions не приймають інструменти разом із роздумами (400): лише reasoning_effort="none"
NO_REASONING_WITH_TOOLS = re.compile(r"gpt-5\.\d")


class AIError(Exception):
    pass


def _responses_input(messages: list[dict]) -> list[dict]:
    """Історія Chat Completions → елементи Responses API (без збереження стану на боці OpenAI)."""
    items: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id", ""),
                          "output": m.get("content") or ""})
            continue
        if m.get("content"):
            items.append({"role": role, "content": m["content"]})
        for tc in m.get("tool_calls") or ():
            fn = tc.get("function") or {}
            items.append({"type": "function_call", "call_id": tc.get("id", ""), "name": fn.get("name", ""),
                          "arguments": fn.get("arguments") or "{}"})
    return items


def _responses_message(data: dict) -> tuple[dict, int, int]:
    """Відповідь Responses API → повідомлення асистента у форматі Chat Completions + токени."""
    texts, calls = [], []
    for item in data.get("output") or ():
        if item.get("type") == "message":
            texts += [c.get("text", "") for c in item.get("content") or () if c.get("type") == "output_text"]
        elif item.get("type") == "function_call":
            calls.append({"id": item.get("call_id", ""), "type": "function",
                          "function": {"name": item.get("name", ""), "arguments": item.get("arguments") or "{}"}})
    message: dict = {"role": "assistant", "content": "".join(texts) or None}
    if calls:
        message["tool_calls"] = calls
    usage = data.get("usage") or {}
    return message, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)


@dataclass(frozen=True)
class Provider:
    base_url: str
    key: str
    model: str
    price: tuple[float, float] | None = None  # USD за 1M токенів (вхід, вихід); має пріоритет над PRICES


@dataclass(frozen=True)
class AIResult:
    text: str
    tokens_in: int
    tokens_out: int
    key_index: int
    model: str
    cost_micro_usd: int | None = None   # з ціною провайдера; None → за PRICES моделі (див. result_cost)


@dataclass(frozen=True)
class ChatResult:
    message: dict  # відповідь асистента як є: role, content, tool_calls?
    tokens_in: int
    tokens_out: int
    key_index: int
    model: str
    cost_micro_usd: int


def cost_micro_usd(model: str, tokens_in: int, tokens_out: int, price: tuple[float, float] | None = None) -> int:
    price_in, price_out = price or PRICES.get(model, (0.0, 0.0))
    return round(tokens_in * price_in + tokens_out * price_out)


def result_cost(result: AIResult) -> int:
    """Вартість виклику: як порахував клієнт (з ціною провайдера), інакше — за PRICES моделі."""
    if result.cost_micro_usd is not None:
        return result.cost_micro_usd
    return cost_micro_usd(result.model, result.tokens_in, result.tokens_out)


class OpenAIClient:
    """OpenAI-сумісний Chat Completions з ланцюжком провайдерів: помилка доступу/ліміту → наступний."""

    def __init__(self, providers: list[Provider] | None = None, http: httpx.AsyncClient | None = None,
                 timeout: float = 15, deadline: float = 25) -> None:
        self._providers = [p for p in (providers or []) if p.key]
        self._http = http
        self._timeout = timeout
        self._deadline = deadline  # загальний ліміт на весь ланцюжок, щоб людина не чекала хвилинами
        self._current = 0

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    @property
    def enabled(self) -> bool:
        return bool(self._providers)

    async def complete(self, system: str, user: str, max_tokens: int = 350) -> AIResult:
        r = await self._request([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                None, max_tokens, self._deadline, need_text=True)
        return AIResult(r.message["content"].strip(), r.tokens_in, r.tokens_out, r.key_index, r.model,
                        r.cost_micro_usd)

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 600,
                   deadline: float | None = None, tool_choice: str = "auto") -> ChatResult:
        """tool_choice="none": інструменти в запиті є (історія з tool_calls валідна), але викликати їх не можна."""
        return await self._request(messages, tools, max_tokens, self._deadline if deadline is None else deadline,
                                   need_text=False, tool_choice=tool_choice)

    async def _request(self, messages: list[dict], tools: list[dict] | None, max_tokens: int, deadline: float,
                       need_text: bool, tool_choice: str = "auto") -> ChatResult:
        if not self._providers:
            raise AIError("no keys")
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self._timeout)
        try:
            async with asyncio.timeout(deadline):
                return await self._run_chain(messages, tools, max_tokens, need_text, tool_choice)
        except TimeoutError:
            raise AIError("timeout") from None

    async def _run_chain(self, messages: list[dict], tools: list[dict] | None, max_tokens: int,
                         need_text: bool, tool_choice: str = "auto") -> ChatResult:
        last_error = "unknown"
        dead_groups: set[tuple[str, str]] = set()  # (url, модель), де сам запит не приймають
        for attempt in range(len(self._providers)):
            index = (self._current + attempt) % len(self._providers)
            p = self._providers[index]
            group = (p.base_url.rstrip("/"), p.model)
            if group in dead_groups:
                continue
            responses = p.model.startswith(RESPONSES_PREFIXES) and p.base_url.rstrip("/") == OPENAI_BASE_URL
            if responses:
                payload = {"model": p.model, "input": _responses_input(messages), "store": False,
                           "max_output_tokens": max(REASONING_MIN_TOKENS, max_tokens * 6),
                           "reasoning": {"effort": REASONING_EFFORT}}
                if tools:
                    payload.update(tool_choice=tool_choice, tools=[
                        {"type": "function", **t["function"]} for t in tools])
            else:
                payload = {"model": p.model, "messages": messages}
                if tools:
                    payload.update(tools=tools, tool_choice=tool_choice)
                if p.model.startswith(REASONING_PREFIXES):
                    payload["max_completion_tokens"] = max(REASONING_MIN_TOKENS, max_tokens * 6)
                    if p.base_url.rstrip("/") == OPENAI_BASE_URL:   # посередники параметра можуть не знати
                        payload["reasoning_effort"] = ("none" if tools and NO_REASONING_WITH_TOOLS.match(p.model)
                                                       else REASONING_EFFORT)
                else:
                    payload.update(max_tokens=max_tokens, temperature=0.4)
            try:
                endpoint = "responses" if responses else "chat/completions"
                resp = await self._http.post(f"{p.base_url.rstrip('/')}/{endpoint}", json=payload,
                                             headers={"Authorization": f"Bearer {p.key}"})
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                last_error = type(e).__name__
                continue
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if responses:
                        message, tokens_in, tokens_out = _responses_message(data)
                    else:
                        message = dict(data["choices"][0]["message"])
                        usage = data.get("usage") or {}
                        tokens_in = int(usage.get("prompt_tokens") or 0)
                        tokens_out = int(usage.get("completion_tokens") or 0)
                    text = (message.get("content") or "").strip()
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    last_error = "bad response"
                    continue
                if not text and (need_text or not message.get("tool_calls")):
                    last_error = "empty response"
                    continue
                self._current = index
                return ChatResult(message, tokens_in, tokens_out, index, p.model,
                                  cost_micro_usd(p.model, tokens_in, tokens_out, p.price))
            last_error = str(resp.status_code)
            if resp.status_code not in RETRY_NEXT:
                # інші ключі тієї ж моделі не допоможуть, а інший провайдер/модель — може
                dead_groups.add(group)
        raise AIError(last_error)
