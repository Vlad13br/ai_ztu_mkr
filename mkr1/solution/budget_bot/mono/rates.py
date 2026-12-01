import time
from collections.abc import Callable

import httpx

from budget_bot.mono.client import BASE_URL


class UsdRate:
    """Курс, за яким моно купує USD (rateBuy), з кешем; при помилці — останній відомий."""

    def __init__(self, http: httpx.AsyncClient | None = None, ttl: float = 3600,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._http = http
        self._ttl = ttl
        self._clock = clock
        self._value: float | None = None
        self._loaded_at: float | None = None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def get(self) -> float | None:
        if self._loaded_at is not None and self._clock() - self._loaded_at < self._ttl:
            return self._value
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=BASE_URL, timeout=15)
        try:
            resp = await self._http.get("/bank/currency")
            data = resp.json() if resp.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            return self._value
        if not isinstance(data, list):
            return self._value
        for r in data:
            if r.get("currencyCodeA") == 840 and r.get("currencyCodeB") == 980:
                value = r.get("rateBuy") or r.get("rateCross")
                if value:
                    self._value, self._loaded_at = float(value), self._clock()
        return self._value
