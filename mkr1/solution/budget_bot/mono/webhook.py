import asyncio
import logging
from collections.abc import Awaitable, Callable

import re

from aiohttp import web
from aiohttp.abc import AbstractAccessLogger

log = logging.getLogger(__name__)

_SECRET_PATH = re.compile(r"^/mono/[^/]+")


def mask_path(path: str) -> str:
    return _SECRET_PATH.sub("/mono/***", path)


class SafeAccessLogger(AbstractAccessLogger):
    """Access-лог без секрету вебхука в URL."""

    def log(self, request, response, time) -> None:
        self.logger.info("%s %s %s %.3fs", request.method, mask_path(request.path), response.status, time)


SecretCheck = Callable[[str], Awaitable[bool]]
EventHandler = Callable[[str, str, dict], Awaitable[None]]


def build_webhook_app(is_known_secret: SecretCheck, on_event: EventHandler) -> web.Application:
    tasks: set[asyncio.Task] = set()

    async def run_safely(secret: str, account: str, item: dict) -> None:
        try:
            await on_event(secret, account, item)
        except Exception:
            log.exception("failed to process Monobank event")

    async def handle(request: web.Request) -> web.Response:
        secret = request.match_info["secret"]
        if not await is_known_secret(secret):
            raise web.HTTPNotFound()
        if request.method == "GET":
            return web.Response(text="ok")  # перевірка URL з боку Monobank
        try:
            payload = await request.json()
        except Exception:
            return web.Response(text="ok")
        if isinstance(payload, dict) and payload.get("type") == "StatementItem":
            data = payload.get("data") or {}
            account, item = data.get("account"), data.get("statementItem")
            if isinstance(account, str) and isinstance(item, dict) and "id" in item:
                task = asyncio.create_task(run_safely(secret, account, item))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        return web.Response(text="ok")  # строго 200 і швидко, інакше моно вимкне вебхук

    app = web.Application()
    app.router.add_route("GET", "/mono/{secret}", handle)
    app.router.add_route("POST", "/mono/{secret}", handle)
    return app
