import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from budget_bot.ai.client import OpenAIClient
from budget_bot.config import Settings
from budget_bot.crypto import TokenCipher
from budget_bot.db.models import User
from budget_bot.events import Notify
from budget_bot.mono.client import MonoClient, MonoClients
from budget_bot.mono.rates import UsdRate

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    cipher: TokenCipher
    mono: MonoClients
    bot: Bot
    notify: Notify
    rates: UsdRate = field(default_factory=UsdRate)
    ai: OpenAIClient = field(default_factory=OpenAIClient)
    ai_strong: OpenAIClient = field(default_factory=OpenAIClient)  # для місячного розбору
    ai_fast: OpenAIClient = field(default_factory=OpenAIClient)  # категоризація: дедлайн 5 с
    advice_cache: dict = field(default_factory=dict)  # (user_id, дата) → поради агента на добу
    _tasks: set[asyncio.Task] = field(default_factory=set)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.timezone)

    def webhook_url(self, user: User) -> str | None:
        base = self.settings.public_base_url.rstrip("/")
        return f"{base}/mono/{user.webhook_secret}" if base else None

    def client_for(self, user: User) -> MonoClient:
        return self.mono.get(user.id, self.cipher.decrypt(user.mono_token_enc))

    def spawn(self, coro: Coroutine) -> None:
        async def run() -> None:
            try:
                await coro
            except Exception:
                log.exception("background task failed")
        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
