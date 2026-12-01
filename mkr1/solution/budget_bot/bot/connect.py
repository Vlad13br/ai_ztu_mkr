import logging
import time
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from budget_bot.bot.keyboards import INFO_BUTTON, accounts_keyboard
from budget_bot.bot.parsing import looks_like_token
from budget_bot.bot.texts import format_connect_greeting
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.db.models import User
from budget_bot.mono.client import MonoAuthError, MonoError
from budget_bot.sync import import_history

log = logging.getLogger(__name__)
router = Router()


class Connect(StatesGroup):
    waiting_token = State()
    choosing_accounts = State()


@router.message(Command("cancel"), StateFilter("*"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Скасовано.")


@router.message(Command("connect"))
async def cmd_connect(message: Message, state: FSMContext) -> None:
    await state.set_state(Connect.waiting_token)
    await message.answer(
        "🔑 Відкрий <b>api.monobank.ua</b>, увійди через QR у застосунку моно, "
        "скопіюй персональний токен і надішли його сюди одним повідомленням.\n\n"
        "Я одразу видалю повідомлення з токеном і збережу його зашифрованим. /cancel — скасувати."
    )


async def _delete(message: Message) -> bool:
    try:
        await message.delete()
        return True
    except TelegramBadRequest:
        return False


@router.message(Connect.waiting_token, F.text, ~F.text.startswith("/"), F.text != INFO_BUTTON)
async def got_token(message: Message, state: FSMContext, ctx: AppContext) -> None:
    token = message.text.strip()
    if not await _delete(message):
        await message.answer("⚠️ Не вдалося видалити повідомлення з токеном — видали його сам.")
    if not looks_like_token(token):
        await message.answer("❌ Це не схоже на токен Monobank (латиниця й цифри, ~44 символи). "
                             "Надішли ще раз або /cancel.")
        return
    status = await message.answer("⏳ Перевіряю токен…")
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        await s.commit()
    client = ctx.mono.probe(token)  # неперевірений токен не витісняє робочий клієнт із кешу
    try:
        info = await client.client_info()
    except MonoAuthError:
        await status.edit_text("❌ Токен не підходить. Перевір і надішли ще раз або /cancel.")
        return
    except MonoError as e:
        await status.edit_text(f"❌ Monobank відповів помилкою ({e.status}). Спробуй пізніше.")
        await state.clear()
        return
    async with ctx.session_factory() as s:
        user = await s.get(User, message.from_user.id)
        await repo.save_mono_connection(s, user, ctx.cipher.encrypt(token), info.get("clientId", ""))
        ctx.mono.adopt(user.id, token, client)  # той самий клієнт — зберігаємо його паузу між запитами
        accounts = await repo.upsert_accounts(s, user.id, info)
        await s.commit()
    await state.set_state(Connect.choosing_accounts)
    await status.edit_text(
        format_connect_greeting(info.get("name", "")),
        reply_markup=accounts_keyboard(accounts),
    )


@router.message(F.text.func(lambda t: looks_like_token(t)), StateFilter("*"))
async def stray_token(message: Message) -> None:
    """Токен надіслали не після /connect (або бот перезапустився і забув стан) — однаково не лишаємо його в чаті."""
    deleted = await _delete(message)
    await message.answer("🔑 Схоже на токен Monobank — " + ("я видалив повідомлення. " if deleted
                         else "видали це повідомлення сам. ") + "Щоб підключити, натисни /connect і надішли його ще раз.")


@router.callback_query(Connect.choosing_accounts, F.data.startswith("acc:"))
async def toggle_account(cb: CallbackQuery, ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        await repo.toggle_tracked(s, cb.data.removeprefix("acc:"), cb.from_user.id)
        await s.commit()
        accounts = await repo.all_accounts(s, cb.from_user.id)
    with suppress(TelegramBadRequest):
        await cb.message.edit_reply_markup(reply_markup=accounts_keyboard(accounts))
    await cb.answer()


@router.callback_query(Connect.choosing_accounts, F.data == "acc_done")
async def accounts_done(cb: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await cb.answer()
    await cb.message.edit_text("⏳ Налаштовую… Monobank дозволяє 1 запит на хвилину, тож імпорт займе кілька хвилин.")
    ctx.spawn(run_initial_import(ctx, cb.from_user.id, cb.message))


async def run_initial_import(ctx: AppContext, user_id: int, status: Message) -> None:
    try:
        await _initial_import(ctx, user_id, status)
    except Exception:
        log.exception("initial import failed for user %s", user_id)
        with suppress(TelegramBadRequest):
            await status.edit_text("❌ Імпорт перервався (Monobank або мережа). Решту історії "
                                   "дотягну автоматично при наступній синхронізації або перезапуску.")


async def _initial_import(ctx: AppContext, user_id: int, status: Message) -> None:
    async with ctx.session_factory() as s:
        user = await s.get(User, user_id)
        account_ids = [a.id for a in await repo.tracked_accounts(s, user_id)]
    if not account_ids:
        await status.edit_text("Не обрано жодної картки. Запусти /connect ще раз.")
        return
    client = ctx.client_for(user)

    url = ctx.webhook_url(user)
    webhook_note = "⚠️ PUBLIC_BASE_URL не задано — нові покупки не приходитимуть миттєво."
    if url:
        try:
            await client.set_webhook(url)
            webhook_note = "🔔 Вебхук увімкнено — про нові покупки писатиму одразу."
        except MonoError as e:
            webhook_note = f"⚠️ Не вдалося встановити вебхук ({e.status}). Перевір тунель і PUBLIC_BASE_URL."

    async def progress(done: int, total: int) -> None:
        with suppress(TelegramBadRequest):
            await status.edit_text(f"{webhook_note}\n\n⏳ Імпортую історію: {done}/{total} (≈1 хв на крок)")

    now = int(time.time())
    from_ts = now - ctx.settings.history_months * 30 * 86_400
    created = await import_history(ctx.session_factory, client, account_ids, from_ts, now, progress)
    await status.edit_text(f"{webhook_note}\n\n✅ Імпортовано {created} транзакцій. Спробуй /report")
