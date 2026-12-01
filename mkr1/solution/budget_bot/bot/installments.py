"""Розстрочки: термін (скільки платежів), резерв до останнього строку й привітання, коли виплачено."""
import logging
from contextlib import suppress
from datetime import date, datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from budget_bot.bot.keyboards import INFO_BUTTON, installment_keyboard
from budget_bot.bot.texts import (
    format_installment_done, format_installment_other, format_installment_question, format_installment_set,
    format_remaining_question,
)
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.db.models import Account, RecurringPayment, Transaction
from budget_bot.domain.categories import INSTALLMENT
from budget_bot.domain.recurring import (
    PAID_EARLY_DAYS, PAID_LATE_DAYS, finished_installments, installment_dues, is_paid, next_due_after,
)

log = logging.getLogger(__name__)
router = Router()

MAX_PAYMENTS = 60


class TermInput(StatesGroup):
    waiting = State()


async def needs_term(session: AsyncSession, user_id: int, tx: Transaction, today: date) -> bool:
    """Платіж розстрочки, для якого термін ще не питали (або попередня розстрочка з тією ж назвою вже закрита)."""
    if tx.category != INSTALLMENT or tx.amount >= 0 or tx.excluded:
        return False
    p = await repo.payment_named(session, user_id, tx.description)
    if p is None or p.total_payments is None:
        return True
    dues = installment_dues(p)
    return dues is not None and today > dues[-1]


async def ask_term_if_needed(ctx: AppContext, send, user_id: int, tx: Transaction, **kw) -> None:
    async with ctx.session_factory() as s:
        ask = await needs_term(s, user_id, tx, datetime.now(ctx.tz).date())
    if ask:
        await send(format_installment_question(tx), reply_markup=installment_keyboard(f"t{tx.id}"), **kw)


async def _own_tx(session: AsyncSession, tx_id: str, user_id: int) -> Transaction | None:
    tx = await session.get(Transaction, tx_id)
    account = await session.get(Account, tx.account_id) if tx is not None else None
    return tx if account is not None and account.user_id == user_id else None


async def _first_unpaid_due(session: AsyncSession, user_id: int, p: RecurringPayment, now: datetime) -> date:
    """Найближчий строк, ще не сплачений наперед: «лишилось 3» після ранньої оплати — це наступні три місяці."""
    tz = now.tzinfo
    first = next_due_after(p.day, now.date())
    since = int(datetime.combine(first - timedelta(days=PAID_EARLY_DAYS), datetime.min.time(), tz).timestamp())
    rows = await repo.tx_rows(session, user_id, since, int(now.timestamp()) + 1)
    done = [(datetime.fromtimestamp(r.time, tz).date(), -r.amount) for r in rows
            if r.amount < 0 and r.description in p.names()]
    return next_due_after(p.day, first) if is_paid(first, done, p.amount) else first


async def _apply(ctx: AppContext, user_id: int, ref: str, count: int) -> RecurringPayment | None:
    async with ctx.session_factory() as s:
        if ref.startswith("t"):
            tx = await _own_tx(s, ref[1:], user_id)
            p = await repo.set_installment_term(s, user_id, tx, count, ctx.tz) if tx is not None else None
        elif ref[1:].isdigit():
            p = await s.get(RecurringPayment, int(ref[1:]))
            first = await _first_unpaid_due(s, user_id, p, datetime.now(ctx.tz)) if p is not None else None
            p = await repo.set_remaining_term(s, int(ref[1:]), user_id, count, first) if p is not None else None
        else:
            p = None
        await s.commit()
    return p


@router.callback_query(F.data.startswith("instq:"))
async def on_term_question(cb: CallbackQuery, ctx: AppContext) -> None:
    pid = cb.data.removeprefix("instq:")
    async with ctx.session_factory() as s:
        p = await s.get(RecurringPayment, int(pid)) if pid.isdigit() else None
    if p is None or p.user_id != cb.from_user.id:
        await cb.answer("Не знайдено", show_alert=True)
        return
    await cb.message.answer(format_remaining_question(p), reply_markup=installment_keyboard(f"p{p.id}"))
    await cb.answer()


@router.callback_query(F.data.startswith("inst:"))
async def on_term(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    ref, _, choice = cb.data.removeprefix("inst:").rpartition(":")
    if choice == "x":
        await state.set_state(TermInput.waiting)
        await state.update_data(ref=ref)
        await cb.message.answer(format_installment_other())
        await cb.answer()
        return
    p = await _apply(ctx, cb.from_user.id, ref, int(choice)) if choice.isdigit() and len(ref) > 1 else None
    if p is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(format_installment_set(p), reply_markup=None)
    await cb.answer("Записав")


@router.message(TermInput.waiting, F.text, ~F.text.startswith("/"), F.text != INFO_BUTTON)
async def got_term(message: Message, ctx: AppContext, state: FSMContext) -> None:
    text = message.text.strip()
    if not text.isdigit() or not 1 <= int(text) <= MAX_PAYMENTS:
        await message.answer(format_installment_other())
        return
    ref = (await state.get_data()).get("ref", "")
    await state.clear()
    p = await _apply(ctx, message.from_user.id, ref, int(text)) if len(ref) > 1 else None
    await message.answer(format_installment_set(p) if p is not None else "Не знайшов цю розстрочку 🤷")


async def close_finished(ctx: AppContext, user_id: int) -> None:
    """Останній строк минув і сплачений — прибираємо з обовʼязкових і вітаємо (раз)."""
    now = datetime.now(ctx.tz)
    async with ctx.session_factory() as s:
        payments = [p for p in await repo.confirmed_recurring(s, user_id) if installment_dues(p) is not None]
        if not payments:
            return
        since = now - timedelta(days=PAID_LATE_DAYS + 45)
        rows = await repo.tx_rows(s, user_id, int(since.timestamp()), int(now.timestamp()) + 1)
        paid: dict[str, list[tuple[date, int]]] = {}
        for p in payments:
            names = set(p.names())
            paid[p.description] = [(datetime.fromtimestamp(r.time, ctx.tz).date(), -r.amount)
                                   for r in rows if r.amount < 0 and r.description in names]
        done = finished_installments(payments, paid, now.date())
        fresh = []
        for p in done:
            p.confirmed = False
            if await repo.log_once(s, user_id, f"inst_done:{p.id}:{p.first_due}", int(now.timestamp())):
                fresh.append(p)
        await s.commit()
    for p in fresh:
        try:
            await ctx.bot.send_message(user_id, format_installment_done(p))
        except Exception:
            log.exception("installment-done notice failed for user %s", user_id)
