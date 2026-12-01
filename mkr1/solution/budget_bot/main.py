import asyncio
import logging
from zoneinfo import ZoneInfo

from budget_bot import lazy_aiogram

lazy_aiogram.install()   # до першого import aiogram: −120 МБ пам'яті

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand
from aiohttp import web

from budget_bot.ai.client import OpenAIClient
from budget_bot.agent.categorize import CATEGORIZE_MODEL, suggest_category
from budget_bot.alerts import make_after_ingest, make_after_update
from budget_bot.bot import (
    commands, connect, control, insights, installments, opportunities, report,
)
from budget_bot.bot.access import AccessMiddleware
from budget_bot.bot.notify import make_notifier
from budget_bot.config import Settings
from budget_bot.context import AppContext
from budget_bot.crypto import TokenCipher
from budget_bot.db import repo
from budget_bot.db.database import init_db, make_session_factory
from budget_bot.events import handle_webhook_event
from budget_bot.mono.client import MonoClients
from budget_bot.mono.webhook import SafeAccessLogger, build_webhook_app
from budget_bot.scheduler import setup_scheduler
from budget_bot.sync import refresh_accounts


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    engine, session_factory = make_session_factory(settings.database_url)
    await init_db(engine)

    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    ctx = AppContext(settings=settings, session_factory=session_factory,
                     cipher=TokenCipher(settings.fernet_key), mono=MonoClients(), bot=bot,
                     notify=make_notifier(bot, ZoneInfo(settings.timezone)),
                     ai=OpenAIClient(settings.ai_chain()),
                     ai_fast=OpenAIClient(settings.ai_chain(CATEGORIZE_MODEL), timeout=5, deadline=5),
                     ai_strong=OpenAIClient(settings.ai_chain(settings.analysis_model), timeout=120, deadline=150))
    ctx.notify = make_notifier(bot, ZoneInfo(settings.timezone),
                               suggest=lambda user, tx: suggest_category(ctx, user.id, tx))
    after_ingest = make_after_ingest(ctx)
    after_update = make_after_update(ctx)

    async def is_known_secret(secret: str) -> bool:
        async with session_factory() as s:
            return await repo.user_by_secret(s, secret) is not None

    async def on_balance_drift(user) -> None:
        # клієнт моно чекає черги до хвилини — не тримаємо вебхук
        ctx.spawn(refresh_accounts(session_factory, ctx.client_for(user), user.id))

    async def on_event(secret: str, account_id: str, item: dict) -> None:
        await handle_webhook_event(session_factory, ctx.notify, secret, account_id, item,
                                   after_ingest=after_ingest, after_update=after_update,
                                   on_balance_drift=on_balance_drift)

    runner = web.AppRunner(build_webhook_app(is_known_secret, on_event), access_log_class=SafeAccessLogger)
    await runner.setup()
    await web.TCPSite(runner, settings.webhook_host, settings.webhook_port).start()

    dp = Dispatcher(ctx=ctx)
    access = AccessMiddleware(settings.allowed_user_ids)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_routers(connect.router, installments.router, report.router, control.router, insights.router, opportunities.router, commands.router)

    await bot.set_my_commands([
        BotCommand(command="today", description="Скільки можна сьогодні"),
        BotCommand(command="overview", description="Загальна картина"),
        BotCommand(command="income", description="Моя зарплата за місяць ($)"),
        BotCommand(command="info", description="Як усім користуватися"),
        BotCommand(command="limit", description="Ліміти на категорії"),
        BotCommand(command="ask", description="Запитати коуча"),
        BotCommand(command="tips", description="Де зекономити"),
        BotCommand(command="groups", description="Групи витрат"),
        BotCommand(command="week", description="Розбір тижня"),
        BotCommand(command="analysis", description="Розбір місяця"),
        BotCommand(command="charts", description="Графіки"),
        BotCommand(command="recurring", description="Регулярні платежі"),
        BotCommand(command="report", description="Куди пішли гроші"),
        BotCommand(command="connect", description="Підключити Monobank"),
        BotCommand(command="settings", description="Налаштування"),
    ])

    scheduler = setup_scheduler(ctx)
    scheduler.start()
    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await runner.cleanup()
        await ctx.ai.aclose()
        await ctx.ai_strong.aclose()
        await ctx.ai_fast.aclose()
        await ctx.rates.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
