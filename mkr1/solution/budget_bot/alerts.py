import logging
from collections.abc import Callable
from datetime import datetime
from functools import partial

from sqlalchemy.ext.asyncio import AsyncSession

from budget_bot.bot.installments import ask_term_if_needed
from budget_bot.bot.keyboards import income_keyboard, intent_keyboard, own_transfer_keyboard
from budget_bot.bot.notify import is_quiet
from budget_bot.bot.texts import (
    format_income_question, format_intent_question, format_limit_alert, format_own_transfer_question,
    format_pace_alert, format_salary_notice,
)
from budget_bot.budget import budget_snapshot, period_bounds, period_limits
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction, User
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import (
    INCOME, INCOME_SKIP_PREFIXES, INSTALLMENT, OTHER, OWN_TRANSFER, is_internal_transfer,
)
from budget_bot.domain.forecast import PayPeriod, pay_period
from budget_bot.domain.big import is_big
from budget_bot.domain.limits import category_spent, crossed_thresholds
from budget_bot.domain.pace import PACE_THRESHOLDS, crossed_upto, pace_threshold
from budget_bot.domain.suspicion import Signal, suspicion_signals
from budget_bot.events import AfterIngest

log = logging.getLogger(__name__)


async def check_limit(session: AsyncSession, user: User, tx: Transaction, now: datetime,
                      period: PayPeriod | None = None) -> tuple[int, int, int] | None:
    if tx.excluded or tx.amount >= 0 or is_big(tx.category, tx.amount):   # разове в ліміт не йде
        return None
    tz = now.tzinfo
    if period is None:
        period = pay_period(now.date(), await repo.salary_dates(session, user, tz), user.payday)
    limit = (await period_limits(session, user.id, period.start, tz)).get(tx.category)
    if not limit:
        return None
    start_ts, _ = period_bounds(period, tz)
    spent = category_spent(await repo.tx_rows(session, user.id, start_ts, int(now.timestamp()) + 1),
                           tx.category)
    # свій новий ліміт — нові пороги; автоліміт, що трохи зрушив від перекатегоризації, — ні
    manual = (await repo.limits_for(session, user.id)).get(tx.category)
    suffix = f":{limit}" if manual else ""
    # по категорії — лише «перевищено»: 50/80% замінив загальний сигнал темпу
    fresh = [t for t in crossed_thresholds(spent, limit) if t >= 100
             if await repo.log_once(session, user.id, f"limit:{tx.category}:{t}:{period.start}{suffix}",
                                    int(now.timestamp()))]
    return (max(fresh), spent, limit) if fresh else None


async def check_pace(session: AsyncSession, user: User, now: datetime, usd_rate: float | None):
    """Гроші на життя йдуть швидше за час: (поріг, знімок) раз на поріг за період, інакше None."""
    snap = await budget_snapshot(session, user, now, usd_rate)
    pool = snap.life_pool
    if pool is None or pool <= 0:
        return None
    start = snap.period.start
    sent = [t for t in PACE_THRESHOLDS if await repo.count_logs(session, user.id, f"pace:{start}:{t}")]
    day_no = (snap.today - start).days + 1
    threshold = pace_threshold(snap.spent_period, pool, day_no, (snap.period.next_payday - start).days, sent)
    if threshold is None:
        return None
    for t in crossed_upto(threshold):
        await repo.log_once(session, user.id, f"pace:{start}:{t}", int(now.timestamp()))
    return threshold, snap


MAX_QUESTIONS_PER_DAY = 3
HISTORY_DAYS = 90


async def question_for(session: AsyncSession, user: User, tx: Transaction, now: datetime,
                       period: PayPeriod) -> list[Signal] | None:
    tz = now.tzinfo
    day = now.date().isoformat()
    if tx.category == OTHER and tx.mark is None:
        return None  # бот уже питає «що це?» у повідомленні про покупку — друге питання зайве
    if await repo.count_logs(session, user.id, f"ask:{day}:") >= MAX_QUESTIONS_PER_DAY:
        return None
    now_ts = int(now.timestamp())
    history = await repo.tx_rows(session, user.id, now_ts - HISTORY_DAYS * 86_400, now_ts + 1)
    fixed = await repo.fixed_descriptions(session, user.id)
    limit = (await period_limits(session, user.id, period.start, tz)).get(tx.category)
    start_ts, end_ts = period_bounds(period, tz)
    spent = category_spent([r for r in history if r.time >= start_ts], tx.category)
    progress = min(1.0, max(0.0, (now_ts - start_ts) / max(1, end_ts - start_ts)))
    row = TxRow(tx.time, tx.amount, tx.category, tx.description, tx.cashback, tx.intent, tx.id, tx.mcc)
    signals = suspicion_signals(row, history, tz, fixed, limit, spent, progress)
    budget_signals = [s for s in signals if s.kind in ("limit", "pace")]
    if budget_signals and await repo.count_logs(session, user.id, f"askcat:{day}:{tx.category}"):
        # про темп/ліміт категорії питаємо раз на день, а не після кожної покупки
        signals = [s for s in signals if s.kind not in ("limit", "pace")]
    if not signals or not await repo.log_once(session, user.id, f"ask:{day}:{tx.id}", now_ts):
        return None
    if any(s.kind in ("limit", "pace") for s in signals):
        await repo.log_once(session, user.id, f"askcat:{day}:{tx.category}", now_ts)
    return signals


def needs_income_question(tx: Transaction) -> bool:
    """Надходження з невідомого джерела: правила не впізнали, і це не кешбек/скасування."""
    return (tx.amount > 0 and tx.category == INCOME and tx.mark is None
            and not (tx.description or "").lower().startswith(INCOME_SKIP_PREFIXES))


def is_fop_transfer(tx: Transaction, account) -> bool:
    """Гроші з ФОП-рахунку йдуть лише на картку — це не витрата, і бот їх не чіпає."""
    return account is not None and account.type == "fop" and tx.category == OWN_TRANSFER


def needs_own_transfer_question(tx: Transaction, account=None) -> bool:
    """Переказ собі на картку поза ботом (не з ФОП): гроші зникають з поля зору — питаємо, на що вони."""
    return (tx.amount < 0 and tx.category == OWN_TRANSFER and tx.mark != "manual"
            and not is_internal_transfer(tx.description) and not is_fop_transfer(tx, account))


def _is_salary(user: User, tx: Transaction) -> bool:
    pattern = (user.salary_pattern or "").lower()
    return bool(pattern) and tx.amount > 0 and (
        pattern in (tx.description or "").lower() or pattern in (tx.counter_name or "").lower())


def make_after_ingest(ctx: AppContext, now: Callable[[], datetime] | None = None) -> AfterIngest:
    clock = now or (lambda: datetime.now(ctx.tz))

    async def salary_notice(user: User, tx: Transaction, at: datetime, quiet: bool) -> None:
        rate = await ctx.rates.get()
        async with ctx.session_factory() as s:
            snap = await budget_snapshot(s, user, at, rate)
            # лише якщо саме ця транзакція почала новий період, і лише раз
            if snap.period.start != datetime.fromtimestamp(tx.time, ctx.tz).date():
                return
            fresh = await repo.log_once(s, user.id, f"salary:{snap.period.start}", int(at.timestamp()))
            await s.commit()
        if fresh:
            await ctx.bot.send_message(user.id, format_salary_notice(snap), disable_notification=quiet)

    async def after_ingest(user: User, account: Account, tx: Transaction) -> None:
        at = clock()
        quiet = is_quiet(at.hour, user.quiet_from, user.quiet_to)
        try:
            if _is_salary(user, tx):
                await salary_notice(user, tx, at, quiet)
                return
            if account.currency_code != 980:
                return
            if needs_own_transfer_question(tx, account):
                await ctx.bot.send_message(user.id, format_own_transfer_question(tx),
                                           reply_markup=own_transfer_keyboard(tx.id), disable_notification=quiet)
                return
            if needs_income_question(tx):
                await ctx.bot.send_message(user.id, format_income_question(tx),
                                           reply_markup=income_keyboard(tx.id), disable_notification=quiet)
                return
            if tx.category == INSTALLMENT:   # ліміт і «навіщо купив» до розстрочки не застосовні
                await ask_term_if_needed(ctx, partial(ctx.bot.send_message, user.id), user.id, tx,
                                         disable_notification=quiet)
                return
            async with ctx.session_factory() as s:
                period = pay_period(at.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
                hit = await check_limit(s, user, tx, at, period)
                await s.commit()
            signals = None
            if not quiet:  # окрема сесія: збій питання не має «зʼїсти» попередження про ліміт
                try:
                    async with ctx.session_factory() as s:
                        signals = await question_for(s, user, tx, at, period)
                        await s.commit()
                except Exception:
                    log.exception("purchase question failed for user %s", user.id)
            if hit:
                threshold, spent, limit = hit
                day_no = (at.date() - period.start).days + 1
                total = (period.next_payday - period.start).days
                await ctx.bot.send_message(
                    user.id, format_limit_alert(tx.category, threshold, spent, limit, day_no, total),
                    disable_notification=quiet)
            if not tx.excluded and tx.amount < 0:
                try:   # окремо: збій темпу не має зʼїсти питання про покупку
                    rate = await ctx.rates.get()
                    async with ctx.session_factory() as s:
                        pace = await check_pace(s, user, at, rate)
                        await s.commit()
                    if pace:
                        await ctx.bot.send_message(user.id, format_pace_alert(*pace), disable_notification=quiet)
                except Exception:
                    log.exception("pace check failed for user %s", user.id)
            if signals:
                await ctx.bot.send_message(user.id, format_intent_question(signals, tx.description, tx.amount),
                                           reply_markup=intent_keyboard(tx.id))
        except Exception:
            log.exception("after-ingest failed for user %s", user.id)
    return after_ingest



def make_after_update(ctx: AppContext, now: Callable[[], datetime] | None = None):
    """Сума транзакції зросла (hold → остаточна): перевіряємо лише ліміт (дублікати відсікає log_once)."""
    clock = now or (lambda: datetime.now(ctx.tz))

    async def after_update(user: User, account: Account, tx: Transaction) -> None:
        if account.currency_code != 980:
            return
        at = clock()
        try:
            async with ctx.session_factory() as s:
                period = pay_period(at.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
                hit = await check_limit(s, user, tx, at, period)
                await s.commit()
            if hit:
                threshold, spent, limit = hit
                day_no = (at.date() - period.start).days + 1
                total = (period.next_payday - period.start).days
                await ctx.bot.send_message(
                    user.id, format_limit_alert(tx.category, threshold, spent, limit, day_no, total),
                    disable_notification=is_quiet(at.hour, user.quiet_from, user.quiet_to))
        except Exception:
            log.exception("after-update failed for user %s", user.id)
    return after_update
