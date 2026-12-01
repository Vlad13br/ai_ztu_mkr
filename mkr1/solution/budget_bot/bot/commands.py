import time
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from budget_bot.bot.keyboards import (
    INFO_BUTTON, after_choice_keyboard, categories_keyboard, main_keyboard, tx_keyboard,
)
from budget_bot.bot.installments import ask_term_if_needed
from budget_bot.bot.parsing import parse_payday, parse_quiet
from budget_bot.bot.texts import format_info, format_rule_saved, format_settings, format_tx_message
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.alerts import is_fop_transfer
from budget_bot.db.models import Account, Transaction
from budget_bot.domain.categories import CATEGORY_NAMES, INCOME, INSTALLMENT, OWN_TRANSFER, TRANSFERS

router = Router()

HELP = (
    "👋 Я твій бюджетний коуч на даних Monobank.\n\n"
    "/connect — підключити Monobank\n"
    "/report — куди пішли гроші цього місяця (/report 9 — за вересень)\n"
    "/today — скільки можна на щоденні покупки сьогодні\n"
    "/overview — загальна картина фінансів\n"
    "/income 1050 — твоя зарплата за місяць у $\n"
    "/limit — ліміти на категорії\n"
    "/recurring — регулярні платежі\n"
    "/ask питання — запитати коуча\n"
    "/tips — де зекономити\n"
    "/groups — групи витрат: необхідне / важливе\n"
    "/week — розбір тижня\n"
    "/analysis — розбір місяця\n"
    "/charts — графіки\n"
    "/save 100$ — план відкладання на місяць\n"
    "/salary acme — як впізнати зарплату\n"
    "/settings — налаштування\n"
    "/payday 5 — день зарплати\n"
    "/quiet 23 8 — тихі години (без звуку)\n\n"
    "Детально про все — кнопка «ℹ️ Info» внизу або /info"
)


@router.message(CommandStart())
async def cmd_start(message: Message, ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        await repo.get_or_create_user(s, message.from_user.id)
        await s.commit()
    await message.answer(HELP, reply_markup=main_keyboard())


@router.message(Command("info"))
@router.message(F.text == INFO_BUTTON)
async def cmd_info(message: Message) -> None:
    await message.answer(format_info(), reply_markup=main_keyboard())


@router.message(Command("settings"))
async def cmd_settings(message: Message, ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        await s.commit()
    await message.answer(format_settings(user))


@router.message(Command("payday"))
async def cmd_payday(message: Message, command: CommandObject, ctx: AppContext) -> None:
    try:
        day = parse_payday(command.args)
    except ValueError:
        await message.answer("Формат: /payday 5 (число від 1 до 31)")
        return
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        user.payday = day
        await s.commit()
    await message.answer(f"✅ День зарплати: {day}")


@router.message(Command("quiet"))
async def cmd_quiet(message: Message, command: CommandObject, ctx: AppContext) -> None:
    try:
        start, end = parse_quiet(command.args)
    except ValueError:
        await message.answer("Формат: /quiet 23 8 (години від 0 до 23; однакові — вимкнути)")
        return
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        user.quiet_from, user.quiet_to = start, end
        await s.commit()
    await message.answer(f"✅ Тихі години: {start}:00–{end}:00")


@router.callback_query(F.data.startswith("cat:"))
async def choose_category(cb: CallbackQuery) -> None:
    tx_id = cb.data.removeprefix("cat:")
    with suppress(TelegramBadRequest):
        await cb.message.edit_reply_markup(reply_markup=categories_keyboard(tx_id))
    await cb.answer()


def _category_from(data: str) -> tuple[str | None, str]:
    """«<tx_id>:<індекс>» → (категорія, tx_id); кривий індекс → (None, …)."""
    tx_id, _, idx = data.rpartition(":")
    if not tx_id or not idx.isdigit() or int(idx) >= len(CATEGORY_NAMES):
        return None, tx_id
    return CATEGORY_NAMES[int(idx)], tx_id


async def _log_ai_outcome(session, user_id: int, tx_id: str, chosen: str) -> None:
    """Чи прийняв власник підказку AI: aicat-ok:<id> або aicat-fix:<id>:<обрана>."""
    keys = await repo.log_keys(session, user_id, f"aicat:{tx_id}:")
    if not keys:
        return
    suggested = next(iter(keys)).split(":", 2)[2]
    key = f"aicat-ok:{tx_id}" if suggested == chosen else f"aicat-fix:{tx_id}:{chosen}"
    await repo.log_once(session, user_id, key, int(time.time()))


async def _own_tx(session, tx_id: str, user_id: int) -> Transaction | None:
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return None
    account = await session.get(Account, tx.account_id)
    return tx if account is not None and account.user_id == user_id else None


@router.callback_query(F.data.startswith("setcat:"))
async def set_category(cb: CallbackQuery, ctx: AppContext) -> None:
    category, tx_id = _category_from(cb.data.removeprefix("setcat:"))
    if category is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    async with ctx.session_factory() as s:
        before = await _own_tx(s, tx_id, cb.from_user.id)
        was_own = before is not None and before.category == OWN_TRANSFER
        if was_own and is_fop_transfer(before, await s.get(Account, before.account_id)):
            await cb.answer("Це переказ з ФОП на картку — не чіпаю", show_alert=True)
            return
        tx = await repo.set_tx_category(s, tx_id, category, user_id=cb.from_user.id)
        if tx is not None:
            await _log_ai_outcome(s, cb.from_user.id, tx_id, category)
        await s.commit()
    if tx is None:
        await cb.answer("Транзакцію не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest):
        # переказ собі щоразу на різне — «запамʼятати» не пропонуємо
        await cb.message.edit_text(format_tx_message(tx), reply_markup=after_choice_keyboard(
            tx_id, CATEGORY_NAMES.index(category), tx.description, allow_remember=not was_own))
    await cb.answer(f"Категорія: {category}")
    if category == INSTALLMENT:
        await ask_term_if_needed(ctx, cb.message.answer, cb.from_user.id, tx)


@router.callback_query(F.data.startswith("own:"))
async def on_own_transfer(cb: CallbackQuery, ctx: AppContext) -> None:
    tx_id = cb.data.removeprefix("own:")
    async with ctx.session_factory() as s:
        tx = await repo.set_tx_category(s, tx_id, OWN_TRANSFER, user_id=cb.from_user.id)
        await s.commit()
    if tx is None:
        await cb.answer("Транзакцію не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(f"{format_tx_message(tx)}\n\nЗаписав: не витрата", reply_markup=None)
    await cb.answer("Добре, не рахую як витрату")


@router.callback_query(F.data.startswith("once:"))
async def on_once(cb: CallbackQuery, ctx: AppContext) -> None:
    with suppress(TelegramBadRequest):
        await cb.message.edit_reply_markup(reply_markup=tx_keyboard(cb.data.removeprefix("once:")))
    await cb.answer("Добре, лише цього разу")


_INCOME_KINDS = {"d": INCOME, "b": TRANSFERS, "o": OWN_TRANSFER}


@router.callback_query(F.data.startswith("inc:"))
async def on_income(cb: CallbackQuery, ctx: AppContext) -> None:
    tx_id, _, kind = cb.data.removeprefix("inc:").rpartition(":")
    if kind == "r":  # повернення за покупку — питаємо, за яку саме категорію
        with suppress(TelegramBadRequest):
            await cb.message.edit_reply_markup(reply_markup=categories_keyboard(tx_id))
        await cb.answer("Обери категорію покупки")
        return
    category = _INCOME_KINDS.get(kind)
    async with ctx.session_factory() as s:
        tx = (await repo.set_tx_category(s, tx_id, category, user_id=cb.from_user.id)
              if category and tx_id else None)
        await s.commit()
    if tx is None:
        await cb.answer("Транзакцію не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(format_tx_message(tx), reply_markup=after_choice_keyboard(
            tx_id, CATEGORY_NAMES.index(category), tx.description))
    await cb.answer(f"Записав: {category}")


@router.callback_query(F.data.startswith("catall:"))
async def set_category_always(cb: CallbackQuery, ctx: AppContext) -> None:
    category, tx_id = _category_from(cb.data.removeprefix("catall:"))
    if category is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    async with ctx.session_factory() as s:
        tx = await _own_tx(s, tx_id, cb.from_user.id)
        if tx is None:
            await cb.answer("Транзакцію не знайдено", show_alert=True)
            return
        if not tx.description.strip():
            await cb.answer("У транзакції немає опису — правило створити не можна", show_alert=True)
            return
        await repo.add_rule(s, cb.from_user.id, "description", tx.description, category)
        changed = await repo.apply_rule_to_past(s, cb.from_user.id, "description", tx.description, category)
        await _log_ai_outcome(s, cb.from_user.id, tx_id, category)
        await s.commit()
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(format_tx_message(tx), reply_markup=tx_keyboard(tx_id))
    await cb.answer(format_rule_saved(tx.description, category, changed), show_alert=True)
    if category == INSTALLMENT:
        tx.category = category   # правило вже застосоване в базі; тут — лише для питання про термін
        await ask_term_if_needed(ctx, cb.message.answer, cb.from_user.id, tx)
