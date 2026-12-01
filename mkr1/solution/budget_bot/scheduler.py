import logging
import time
from contextlib import suppress
from datetime import datetime, timedelta

from aiogram.types import BufferedInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from budget_bot.bot.insights import send_anomaly_alerts, send_worth_questions
from budget_bot.bot.installments import close_finished
from budget_bot.bot.opportunities import send_weekly_best, verify_due, warm_advice
from budget_bot.bot.control import analysis_text, limits_chart, refresh_recurring, today_text, weekly_text
from budget_bot.bot.texts import split_message
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.domain.forecast import pay_period
from budget_bot.mono.client import MonoAuthError
from budget_bot.sync import backfill, ensure_webhook

log = logging.getLogger(__name__)

ANALYSIS_RETRY_DAYS = 3   # розбір місяця — з 1-го по 3-й ранок після зарплати, доки не відправиться


async def daily_maintenance(ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        users = await repo.connected_users(s)
    for user in users:
        try:
            client = ctx.client_for(user)
            url = ctx.webhook_url(user)
            if url and await ensure_webhook(ctx.session_factory, client, user.id, url):
                log.info("webhook re-registered for user %s", user.id)
            lookback = ctx.settings.history_months * 30 * 86_400
            created = await backfill(ctx.session_factory, client, user.id, int(time.time()), lookback)
            log.info("backfill for user %s: %s new transactions", user.id, created)
            await refresh_recurring(ctx, user.id)
        except MonoAuthError:
            log.warning("Monobank rejected the token for user %s", user.id)
            try:
                await _notify_revoked_token(ctx, user.id)
            except Exception:   # збій сповіщення одного користувача не зупиняє решту
                log.exception("revoked-token notice failed for user %s", user.id)
        except Exception:
            log.exception("daily maintenance failed for user %s", user.id)


async def _notify_revoked_token(ctx: AppContext, user_id: int) -> None:
    now = datetime.now(ctx.tz)
    async with ctx.session_factory() as s:
        fresh = await repo.log_once(s, user_id, f"auth:{now.date()}", int(now.timestamp()))
        await s.commit()
    if fresh:
        with suppress(Exception):
            await ctx.bot.send_message(user_id, "⚠️ Monobank більше не приймає твій токен (його відкликали або "
                                                "він застарів). Нові покупки не надходять — підключи заново: /connect")


async def morning_digest(ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        users = await repo.connected_users(s)
    for user in users:
        try:   # закрита розстрочка звільняє гроші — спершу вона, тоді «можна сьогодні»
            await close_finished(ctx, user.id)
        except Exception:
            log.exception("closing installments failed for user %s", user.id)
        try:
            await ctx.bot.send_message(user.id, await today_text(ctx, user.id))
        except Exception:
            log.exception("morning digest failed for user %s", user.id)
        try:   # окремо: збій «можна сьогодні» не має зʼїсти розбір місяця
            await maybe_monthly_analysis(ctx, user, datetime.now(ctx.tz))
        except Exception:
            log.exception("monthly analysis failed for user %s", user.id)
        for extra in (send_anomaly_alerts, send_worth_questions, verify_due, warm_advice, send_weekly_best):   # окремо: збій одного не блокує інше
            try:
                await extra(ctx, user, datetime.now(ctx.tz))
            except Exception:
                log.exception("%s failed for user %s", extra.__name__, user.id)


async def maybe_monthly_analysis(ctx: AppContext, user, now: datetime) -> None:
    """Наступного ранку після зарплати — розбір минулого місяця (один раз).
    Бот лежав чи відправка впала — пробуємо ще два ранки; позначаємо відправленим лише після відправки."""
    key = None
    async with ctx.session_factory() as s:
        period = pay_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        if not 1 <= (now.date() - period.start).days <= ANALYSIS_RETRY_DAYS:
            return
        key = f"analysis:{period.start}"
        if await repo.count_logs(s, user.id, key):
            return
    for part in split_message(await analysis_text(ctx, user.id)):
        await ctx.bot.send_message(user.id, part)
    async with ctx.session_factory() as s:
        await repo.log_once(s, user.id, key, int(now.timestamp()))
        await s.commit()


async def weekly_review(ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        users = await repo.connected_users(s)
    for user in users:
        try:
            for part in split_message(await weekly_text(ctx, user.id)):
                await ctx.bot.send_message(user.id, part)
            png = await limits_chart(ctx, user.id)
            if png:
                await ctx.bot.send_photo(user.id, BufferedInputFile(png, "limits.png"),
                                         caption="🎯 Ліміти на цей місяць")
        except Exception:
            log.exception("weekly review failed for user %s", user.id)


def setup_scheduler(ctx: AppContext) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=ctx.tz)
    scheduler.add_job(daily_maintenance, "cron", hour=4, minute=0, args=[ctx])
    scheduler.add_job(morning_digest, "cron", hour=9, minute=0, args=[ctx])
    scheduler.add_job(weekly_review, "cron", day_of_week="sun", hour=20, minute=0, args=[ctx])
    # при старті: URL тунелю міг змінитися, а за час простою — накопичитися транзакції
    scheduler.add_job(daily_maintenance, "date", run_date=datetime.now(ctx.tz) + timedelta(seconds=10), args=[ctx])
    return scheduler
