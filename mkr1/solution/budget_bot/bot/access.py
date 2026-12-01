from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery


class AccessMiddleware(BaseMiddleware):
    def __init__(self, allowed: Iterable[int]) -> None:
        self.allowed = set(allowed)

    async def __call__(self, handler: Callable[[Any, dict], Awaitable[Any]], event: Any, data: dict) -> Any:
        user = getattr(event, "from_user", None)
        if user is None or user.id not in self.allowed:
            return None
        message = event.message if isinstance(event, CallbackQuery) else event   # кнопка → її повідомлення
        chat = getattr(message, "chat", None)
        if chat is not None and chat.type != "private":
            return None   # баланси й витрати — лише в особистому чаті, не в групі
        return await handler(event, data)
