import asyncio
import time
from collections.abc import Awaitable, Callable

import httpx

BASE_URL = "https://api.monobank.ua"
MAX_RANGE = 2_682_000          # 31 доба + 1 година — ліміт Monobank
WINDOW = 31 * 86_400           # наш крок імпорту
PAGE_SIZE = 500                # захисна пагінація (у чинній документації ліміт не вказано)


class MonoError(Exception):
    def __init__(self, status: int, description: str = "") -> None:
        super().__init__(f"Monobank API {status}: {description}")
        self.status = status
        self.description = description


class MonoAuthError(MonoError):
    pass


def split_windows(from_ts: int, to_ts: int, size: int = WINDOW) -> list[tuple[int, int]]:
    windows = []
    start = from_ts
    while start < to_ts:
        end = min(start + size, to_ts)
        windows.append((start, end))
        start = end
    return windows


class MonoClient:
    def __init__(
        self,
        token: str,
        *,
        http: httpx.AsyncClient | None = None,
        interval: float = 61.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_retries: int = 3,
    ) -> None:
        self._token = token
        self._http = http or httpx.AsyncClient(base_url=BASE_URL, timeout=30)
        self._interval = interval
        self._sleep = sleep
        self._clock = clock
        self._max_retries = max_retries
        self._lock = asyncio.Lock()
        self._last_call: float | None = None

    async def _wait_turn(self) -> None:
        if self._last_call is None:
            return
        delay = self._interval - (self._clock() - self._last_call)
        if delay > 0:
            await self._sleep(delay)

    async def _request(self, method: str, path: str, json: dict | None = None):
        async with self._lock:
            for attempt in range(self._max_retries + 1):
                await self._wait_turn()
                self._last_call = self._clock()
                try:
                    resp = await self._http.request(method, path, headers={"X-Token": self._token}, json=json)
                except (httpx.HTTPError, UnicodeError) as e:
                    raise MonoError(0, type(e).__name__) from e
                if resp.status_code == 429 and attempt < self._max_retries:
                    continue
                if resp.status_code == 200:
                    return resp.json() if resp.content else None
                try:
                    description = resp.json().get("errorDescription", "")
                except ValueError:
                    description = resp.text[:200]
                if resp.status_code in (401, 403):
                    raise MonoAuthError(resp.status_code, description)
                raise MonoError(resp.status_code, description)

    async def client_info(self) -> dict:
        return await self._request("GET", "/personal/client-info")

    async def set_webhook(self, url: str) -> None:
        await self._request("POST", "/personal/webhook", json={"webHookUrl": url})

    async def statement_window(self, account: str, from_ts: int, to_ts: int) -> list[dict]:
        if to_ts - from_ts > MAX_RANGE:
            raise ValueError("statement range exceeds 31 days + 1 hour")
        seen: dict[str, dict] = {}
        cur_to = to_ts
        while True:
            page = await self._request("GET", f"/personal/statement/{account}/{from_ts}/{cur_to}") or []
            for item in page:
                seen[item["id"]] = item
            if len(page) < PAGE_SIZE:
                break
            oldest = min(int(item["time"]) for item in page)
            if oldest >= cur_to or oldest <= from_ts:
                break
            cur_to = oldest
        return sorted(seen.values(), key=lambda it: it["time"])


class MonoClients:
    """Один MonoClient на користувача: спільна черга запитів на токен."""

    def __init__(self, **client_kwargs) -> None:
        self._clients: dict[int, tuple[str, MonoClient]] = {}
        self._kwargs = client_kwargs

    def probe(self, token: str) -> MonoClient:
        """Окремий клієнт для перевірки нового токена — кеш не чіпає."""
        return MonoClient(token, **self._kwargs)

    def adopt(self, user_id: int, token: str, client: MonoClient) -> None:
        self._clients[user_id] = (token, client)

    def get(self, user_id: int, token: str) -> MonoClient:
        cached = self._clients.get(user_id)
        if cached and cached[0] == token:
            return cached[1]
        client = MonoClient(token, **self._kwargs)
        self._clients[user_id] = (token, client)
        return client
