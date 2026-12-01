import subprocess
import sys

# в окремому процесі: у тестах aiogram уже імпортований. Проганяє справжній шлях aiogram з лінивими моделями:
# розбір оновлень, фільтри F.data, стан діалогу (FSM), відповіді, редагування, фото, файли, розбір відповідей Telegram.
# Мережу замінює справжня AiohttpSession без make_request
SCRIPT = r"""
from budget_bot.lazy_aiogram import install
install()
import asyncio, json
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BotCommand, BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup, Update)

CHAT = {"id": 1, "type": "private"}
USER = {"id": 1, "is_bot": False, "first_name": "V"}
MSG = {"message_id": 2, "date": 0, "chat": CHAT, "from": USER, "text": "ok"}
PHOTO = {**MSG, "photo": [{"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1}]}
sent = []

class FakeSession(AiohttpSession):
    async def make_request(self, bot, method, timeout=None):
        self.build_form_data(bot, method)
        name = type(method).__name__
        sent.append(name)
        result = True if method.__returning__ is bool else PHOTO if name == "SendPhoto" else MSG
        return self.check_response(bot, method, 200, json.dumps({"ok": True, "result": result})).result

class Ask(StatesGroup):
    token = State()

router = Router()
KB = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Так", callback_data="yes")]])

@router.message(Command("start"))
async def start(message: Message, state: FSMContext):
    await state.set_state(Ask.token)
    await message.answer("<b>Токен?</b>", reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Скасувати")]],
                                                                         resize_keyboard=True))

@router.message(Ask.token, F.text)
async def token(message: Message, state: FSMContext):
    await state.update_data(token=message.text)
    assert (await state.get_data())["token"] == "abc"
    await state.clear()
    reply = await message.answer("Підтвердити?", reply_markup=KB)
    await reply.edit_reply_markup(reply_markup=None)
    photo = await message.answer_photo(BufferedInputFile(b"png", filename="c.png"), caption="графік")
    assert photo.photo[0].file_id == "f"
    await message.answer_document(BufferedInputFile(b"a;b", filename="x.csv"))
    await message.bot.send_chat_action(message.chat.id, "typing")

@router.callback_query(F.data == "yes")
async def yes(cb: CallbackQuery):
    await cb.message.edit_text("Готово", reply_markup=KB)
    await cb.answer("ok")
    await cb.message.delete()

def update(i, **kw):
    return Update.model_validate({"update_id": i, **kw})

async def main():
    bot = Bot("1:TEST", session=FakeSession())
    await bot.set_my_commands([BotCommand(command="report", description="Звіт")])
    await bot.send_message(1, "привіт")
    dp = Dispatcher()
    dp.include_router(router)
    await dp.feed_update(bot, update(1, message={**MSG, "text": "/start",
                                                 "entities": [{"type": "bot_command", "offset": 0, "length": 6}]}))
    await dp.feed_update(bot, update(2, message={**MSG, "text": "abc"}))
    await dp.feed_update(bot, update(3, callback_query={"id": "c", "from": USER, "chat_instance": "i",
                                                        "message": MSG, "data": "yes"}))
    print("SENT", sent)

asyncio.run(main())
"""
EXPECTED = ["SetMyCommands", "SendMessage", "SendMessage", "SendMessage", "EditMessageReplyMarkup", "SendPhoto",
            "SendDocument", "SendChatAction", "EditMessageText", "AnswerCallbackQuery", "DeleteMessage"]


def test_aiogram_works_with_lazy_models():
    out = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-3000:]
    assert out.stdout.strip() == f"SENT {EXPECTED}"


def test_breaks_without_namespace():
    # контроль: якщо методу не дати простір імен типів, тест вище мав би впасти
    bad = SCRIPT.replace("install()\n", "install()\nimport aiogram.methods as _m; "
                                        "_m.SendMessage.__pydantic_parent_namespace__ = None\n", 1)
    assert subprocess.run([sys.executable, "-c", bad], capture_output=True, text=True, timeout=120).returncode != 0
