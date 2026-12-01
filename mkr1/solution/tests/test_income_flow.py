from types import SimpleNamespace
from zoneinfo import ZoneInfo

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from budget_bot.bot import control
from budget_bot.db import repo
from tests.factories import client_info


class FakeMessage:
    def __init__(self, text):
        self.text = text
        self.from_user = SimpleNamespace(id=1)
        self.answers = []

    async def answer(self, text, **kw):
        self.answers.append(text)


class FakeRates:
    async def get(self):
        return 40.0


def fsm():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


async def make_ctx(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
    return SimpleNamespace(tz=ZoneInfo("Europe/Kyiv"), session_factory=session_factory, rates=FakeRates())


async def test_income_without_amount_asks_and_accepts_next_message(session_factory):
    ctx, state = await make_ctx(session_factory), fsm()
    first = FakeMessage("/income")
    await control.cmd_income(first, SimpleNamespace(args=None), ctx, state)
    assert "Скільки" in first.answers[0]
    assert await state.get_state() == control.IncomeInput.waiting.state

    reply = FakeMessage("1075")
    await control.got_income(reply, ctx, state)
    assert "$1 075" in reply.answers[0]
    assert await state.get_state() is None
    async with session_factory() as s:
        from budget_bot.db.models import PeriodIncome
        from sqlalchemy import select
        [inc] = (await s.scalars(select(PeriodIncome))).all()
        assert inc.amount_usd == 107_500 and inc.amount_uah == 4_300_000


async def test_income_bad_reply_keeps_waiting(session_factory):
    ctx, state = await make_ctx(session_factory), fsm()
    await state.set_state(control.IncomeInput.waiting)
    reply = FakeMessage("тисяча")
    await control.got_income(reply, ctx, state)
    assert "доларах" in reply.answers[0]
    assert await state.get_state() == control.IncomeInput.waiting.state


async def test_income_with_amount_saves_directly(session_factory):
    ctx, state = await make_ctx(session_factory), fsm()
    msg = FakeMessage("/income $1 050")
    await control.cmd_income(msg, SimpleNamespace(args="$1 050"), ctx, state)
    assert "$1 050" in msg.answers[0]
