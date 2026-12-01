import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, tzinfo

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from budget_bot.bot.keyboards import categories_keyboard, suggestion_keyboard, tx_keyboard
from budget_bot.bot.texts import format_tx_message
from budget_bot.db.models import Transaction, User
from budget_bot.domain.categories import EMOJI, OTHER, TRANSFERS
from budget_bot.events import Notify

log = logging.getLogger(__name__)


def is_quiet(hour: int, quiet_from: int, quiet_to: int) -> bool:
    if quiet_from == quiet_to:
        return False
    if quiet_from < quiet_to:
        return quiet_from <= hour < quiet_to
    return hour >= quiet_from or hour < quiet_to


def needs_category(tx: Transaction) -> bool:
    return tx.amount < 0 and (tx.category == TRANSFERS or (tx.category == OTHER and tx.mark is None))


def notification(tx: Transaction, suggestion: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    text = format_tx_message(tx)
    if suggestion and needs_category(tx):
        return f"{text}\n\n🤖 Схоже на: {EMOJI.get(suggestion, '')} {suggestion}", suggestion_keyboard(tx.id, suggestion)
    if tx.category == TRANSFERS and tx.amount < 0:
        # переказ людині сам по собі нічого не каже — одразу питаємо, на що
        return f"{text}\n\n❓ На що це?", categories_keyboard(tx.id)
    if tx.category == OTHER and tx.amount < 0 and tx.mark is None:
        return f"{text}\n\n❓ Не знаю, що це — обери категорію", categories_keyboard(tx.id)
    return text, tx_keyboard(tx.id)


def make_notifier(bot: Bot, tz: tzinfo,
                  suggest: Callable[[User, Transaction], Awaitable[str | None]] | None = None) -> Notify:
    async def notify(user: User, tx: Transaction) -> None:
        quiet = is_quiet(datetime.now(tz).hour, user.quiet_from, user.quiet_to)
        suggestion = None
        if suggest is not None and needs_category(tx):
            try:
                suggestion = await suggest(user, tx)
            except Exception:
                log.exception("category suggestion failed")
        text, keyboard = notification(tx, suggestion)
        await bot.send_message(user.id, text, reply_markup=keyboard, disable_notification=quiet)
    return notify
