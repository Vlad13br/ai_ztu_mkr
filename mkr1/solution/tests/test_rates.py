import httpx
import respx

from budget_bot.mono.rates import UsdRate

RATES = [{"currencyCodeA": 978, "currencyCodeB": 980, "rateBuy": 45.0, "rateSell": 46.0},
         {"currencyCodeA": 840, "currencyCodeB": 980, "rateBuy": 41.5, "rateSell": 42.1}]


@respx.mock
async def test_usd_rate_uses_rate_buy_and_caches():
    route = respx.get("https://api.monobank.ua/bank/currency").mock(return_value=httpx.Response(200, json=RATES))
    rate = UsdRate()
    assert await rate.get() == 41.5
    assert await rate.get() == 41.5
    assert route.call_count == 1


@respx.mock
async def test_usd_rate_falls_back_to_last_known():
    now = [0.0]
    route = respx.get("https://api.monobank.ua/bank/currency")
    route.side_effect = [httpx.Response(200, json=RATES), httpx.Response(429, json={})]
    rate = UsdRate(clock=lambda: now[0], ttl=10)
    assert await rate.get() == 41.5
    now[0] = 100
    assert await rate.get() == 41.5


@respx.mock
async def test_usd_rate_none_when_never_loaded():
    respx.get("https://api.monobank.ua/bank/currency").mock(side_effect=httpx.ConnectError("x"))
    assert await UsdRate().get() is None


@respx.mock
async def test_usd_rate_ignores_non_list_payload():
    respx.get("https://api.monobank.ua/bank/currency").mock(
        return_value=httpx.Response(200, json={"errorDescription": "Too many requests"}))
    assert await UsdRate().get() is None
