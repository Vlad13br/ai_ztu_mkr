import json

import httpx
import pytest
import respx

from budget_bot.mono.client import (
    MAX_RANGE, WINDOW, MonoAuthError, MonoClient, MonoClients, MonoError, split_windows,
)

BASE = "https://api.monobank.ua"


class FakeTime:
    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(ft=None, **kw):
    ft = ft or FakeTime()
    return MonoClient("tok", sleep=ft.sleep, clock=ft.clock, **kw), ft


@respx.mock(base_url=BASE)
async def test_client_info_sends_token(respx_mock):
    route = respx_mock.get("/personal/client-info").mock(return_value=httpx.Response(200, json={"clientId": "c"}))
    client, _ = make_client()
    assert await client.client_info() == {"clientId": "c"}
    assert route.calls[0].request.headers["X-Token"] == "tok"


@respx.mock(base_url=BASE)
async def test_second_call_waits_interval(respx_mock):
    respx_mock.get("/personal/client-info").mock(return_value=httpx.Response(200, json={}))
    client, ft = make_client()
    await client.client_info()
    await client.client_info()
    assert ft.sleeps == [pytest.approx(61.0)]


@respx.mock(base_url=BASE)
async def test_retries_on_429(respx_mock):
    respx_mock.get("/personal/client-info").mock(
        side_effect=[httpx.Response(429, json={"errorDescription": "Too many requests"}),
                     httpx.Response(200, json={"ok": 1})]
    )
    client, ft = make_client()
    assert await client.client_info() == {"ok": 1}
    assert len(ft.sleeps) == 1


@respx.mock(base_url=BASE)
async def test_auth_error(respx_mock):
    respx_mock.get("/personal/client-info").mock(
        return_value=httpx.Response(403, json={"errorDescription": "Unknown 'X-Token'"}))
    client, _ = make_client()
    with pytest.raises(MonoAuthError):
        await client.client_info()


@respx.mock(base_url=BASE)
async def test_other_error(respx_mock):
    respx_mock.get("/personal/client-info").mock(return_value=httpx.Response(500, text="boom"))
    client, _ = make_client()
    with pytest.raises(MonoError) as e:
        await client.client_info()
    assert e.value.status == 500


@respx.mock(base_url=BASE)
async def test_set_webhook_posts_url(respx_mock):
    route = respx_mock.post("/personal/webhook").mock(return_value=httpx.Response(200))
    client, _ = make_client()
    await client.set_webhook("https://x.example/mono/s")
    assert json.loads(route.calls[0].request.content) == {"webHookUrl": "https://x.example/mono/s"}


@respx.mock(base_url=BASE)
async def test_statement_paginates(respx_mock):
    page1 = [{"id": f"p{i}", "time": 2000 - i} for i in range(500)]   # 2000..1501
    page2 = [{"id": "p499", "time": 1501}, {"id": "q1", "time": 1400}, {"id": "q2", "time": 1300}]
    route = respx_mock.get(path__regex=r"^/personal/statement/acc/1000/\d+$").mock(
        side_effect=[httpx.Response(200, json=page1), httpx.Response(200, json=page2)])
    client, _ = make_client()
    items = await client.statement_window("acc", 1000, 3000)
    assert len(items) == 502
    assert [it["time"] for it in items] == sorted(it["time"] for it in items)
    assert route.calls[1].request.url.path == "/personal/statement/acc/1000/1501"


async def test_statement_rejects_too_long_range():
    client, _ = make_client()
    with pytest.raises(ValueError):
        await client.statement_window("acc", 0, MAX_RANGE + 1)


def test_split_windows_covers_range():
    windows = split_windows(0, WINDOW * 2 + 10)
    assert windows == [(0, WINDOW), (WINDOW, 2 * WINDOW), (2 * WINDOW, 2 * WINDOW + 10)]
    assert all(b - a <= MAX_RANGE for a, b in windows)


def test_split_windows_empty():
    assert split_windows(100, 100) == []


def test_clients_cache_per_token():
    clients = MonoClients()
    a = clients.get(1, "t1")
    assert clients.get(1, "t1") is a
    assert clients.get(1, "t2") is not a


@respx.mock(base_url=BASE)
async def test_network_error_becomes_mono_error(respx_mock):
    respx_mock.get("/personal/client-info").mock(side_effect=httpx.ConnectError("down"))
    client, _ = make_client()
    with pytest.raises(MonoError) as e:
        await client.client_info()
    assert e.value.status == 0
