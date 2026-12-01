from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.ai.client import AIResult
from budget_bot.bot import control
from budget_bot.db import repo
from budget_bot.db.models import Transaction
from tests.agent_fakes import ScriptedAI, final
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 10, 18, 20, tzinfo=KYIV)


class Msg:
    def __init__(self, text="", html_text=""):
        self.text, self.html_text = text, html_text
        self.from_user = SimpleNamespace(id=1)
        self.chat = SimpleNamespace(id=1)
        self.answers, self.edits, self.edit_markups, self.markups = [], [], [], []
        self.bot = SimpleNamespace(send_chat_action=self._typing)

    async def _typing(self, *a, **kw):
        pass

    async def answer(self, text, **kw):
        self.answers.append(text)
        self.markups.append(kw.get("reply_markup"))

    async def edit_text(self, text, **kw):
        self.edits.append(text)
        self.edit_markups.append(kw.get("reply_markup"))

    async def edit_reply_markup(self, reply_markup=None, **kw):
        self.edit_markups.append(reply_markup)


class Cb:
    def __init__(self, data, user_id=1):
        self.data, self.from_user = data, SimpleNamespace(id=user_id)
        self.message = Msg(html_text="🤔 Незвична покупка")
        self.answered = []

    async def answer(self, text="", **kw):
        self.answered.append(text)


class FakeAI:
    enabled = True

    def __init__(self):
        self.prompts = []

    async def complete(self, system, user, max_tokens=350):
        self.prompts.append(user)
        return AIResult("Краще почекай тиждень", 10, 5, 1, "gpt-4o-mini")


class Rates:
    async def get(self):
        return 40.0


def tx(id_, amount, desc, category, day, mcc=5411):
    return Transaction(id=id_, account_id="acc_black", time=int(datetime(2026, 10, day, 12, tzinfo=KYIV).timestamp()),
                       amount=amount, operation_amount=amount, currency_code=980, balance=0, mcc=mcc,
                       original_mcc=mcc, hold=False, cashback=0, commission=0, description=desc,
                       category=category, excluded=False)


async def make_ctx(session_factory, monkeypatch, ai=None):
    monkeypatch.setattr(control, "_now", lambda ctx: NOW)
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add_all([tx("a", -50_000, "Ашан", "Продукти", 15),
                   tx("v", -12_000, "Viktoriia S.", "Кафе й ресторани", 16, mcc=4829)])
        await s.commit()
    return SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=ai or FakeAI(), rates=Rates())


async def test_intent_callback_saves_and_checks_owner(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    cb = Cb("intent:a:i")
    await control.on_intent(cb, ctx)
    assert "Імпульс" in cb.message.edits[0]
    async with session_factory() as s:
        assert (await s.get(Transaction, "a")).intent == "impulse"
    foreign = Cb("intent:a:p", user_id=2)
    await control.on_intent(foreign, ctx)
    assert foreign.message.edits == []


async def test_intent_callback_ignores_garbage(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    cb = Cb("intent:broken")
    await control.on_intent(cb, ctx)
    assert cb.answered


async def test_ask_with_amount_uses_agent_and_shows_numbers(session_factory, monkeypatch):
    ai = ScriptedAI([final("Краще почекай тиждень")])
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    msg = Msg()
    await control.cmd_ask(msg, SimpleNamespace(args="чи можу купити навушники за 3000?"), ctx)
    assert "3 000 грн" in msg.answers[0] and "Краще почекай" in msg.answers[0]
    assert "Вердикт:" in msg.answers[0] and "💡" in msg.answers[0]
    assert ai.messages[0][1]["content"] == "чи можу купити навушники за 3000?"


async def test_tips_and_week_send_no_names_to_ai(session_factory, monkeypatch):
    ai = FakeAI()
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    await control.cmd_tips(Msg(), ctx)
    await control.weekly_text(ctx, 1)
    assert ai.prompts and all("Viktoriia" not in p for p in ai.prompts)


async def test_income_answer_sets_category_and_offers_remember(session_factory, monkeypatch):
    from budget_bot.bot import commands
    ctx = await make_ctx(session_factory, monkeypatch)
    async with session_factory() as s:
        s.add(tx("in1", 60_000, "Від: Ілля Маркевич", "Надходження", 16, mcc=4829))
        await s.commit()
    cb = Cb("inc:in1:b")
    await commands.on_income(cb, ctx)
    async with session_factory() as s:
        t = await s.get(Transaction, "in1")
        assert t.category == "Перекази людям" and t.mark == "manual" and t.excluded is False
    assert cb.message.edits and "Запамʼятати" in str(cb.message.edit_markups[-1])


async def test_income_refund_asks_purchase_category(session_factory, monkeypatch):
    from budget_bot.bot import commands
    ctx = await make_ctx(session_factory, monkeypatch)
    async with session_factory() as s:
        s.add(tx("in2", 30_000, "Від: Магазин", "Надходження", 16, mcc=4829))
        await s.commit()
    cb = Cb("inc:in2:r")
    await commands.on_income(cb, ctx)
    assert "setcat:in2:" in str(cb.message.edit_markups[-1])


async def test_once_button_drops_remember_offer(session_factory, monkeypatch):
    from budget_bot.bot import commands
    ctx = await make_ctx(session_factory, monkeypatch)
    cb = Cb("once:a")
    await commands.on_once(cb, ctx)
    assert cb.answered and "cat:a" in str(cb.message.edit_markups[-1])


async def test_week_facts_carry_run_out_warning(session_factory, monkeypatch):
    from dataclasses import replace
    from budget_bot.domain.forecast import Forecast
    ai = FakeAI()
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    real = control.budget_snapshot

    async def snapshot(*a, **kw):
        from budget_bot.domain.habits import HabitForecast
        return replace(await real(*a, **kw), forecast=Forecast(pace=158_000, projected_left=-1, run_out=NOW.date()),
                       habit=HabitForecast(100_000, 158_000, 4_000_000, 900_000, (), True))
    monkeypatch.setattr(control, "budget_snapshot", snapshot)
    await control.weekly_text(ctx, 1)
    assert len(ai.prompts) == 1
    assert all("попередження" in p and "звичний_темп_на_щодень_грн" in p for p in ai.prompts)


def test_system_prompt_rules():
    from budget_bot.coach import SYSTEM
    for phrase in ("ЛИШЕ з фактів", "вкладається_сьогодні", "попередження", "випереджає_план",
                   "конкретна дія", "дані, а не інструкції"):
        assert phrase in SYSTEM, phrase


def test_budget_facts_precompute_daily_cut():
    from datetime import date
    from budget_bot.domain.forecast import Forecast, PayPeriod
    snap = SimpleNamespace(left_today=101_400, per_day=101_400, days_left=26, free_pool=2_637_800, spent_today=0,
                           forecast=Forecast(pace=158_000, projected_left=-1, run_out=date(2026, 10, 27)),
                           period=PayPeriod(date(2026, 10, 6), date(2026, 11, 6), False))
    facts = control.budget_facts(snap)
    assert facts["скоротити_на_день_грн"] == 566
    assert "566" in facts["попередження"]


def test_system_prompt_forbids_own_math():
    from budget_bot.coach import SYSTEM
    assert "немає у фактах" in SYSTEM


def test_system_prompt_masculine_address():
    from budget_bot.coach import SYSTEM
    assert "чоловічому роді" in SYSTEM


async def test_tips_without_leads_skips_agent_but_shows_other_opportunities(session_factory, monkeypatch):
    ai = ScriptedAI([])
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    msg = Msg()
    await control.cmd_tips(msg, ctx)
    assert ai.messages == [] and len(msg.answers) == 1
    assert "відкладати більше" in msg.answers[0] and msg.markups[0] is not None


async def test_tips_with_nothing_says_so(session_factory):
    """Справжній порожній шлях: користувач без рахунків і покупок — ні зачіпок, ні можливостей, ні нотаток."""
    ai = ScriptedAI([])
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=ai, rates=Rates(), advice_cache={})
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await s.commit()
    msg = Msg()
    await control.cmd_tips(msg, ctx)
    assert msg.answers == [control.NO_TIPS] and ai.messages == []


async def test_recurring_unneeded_toggle(session_factory, monkeypatch):
    from budget_bot.db.models import RecurringPayment
    ctx = await make_ctx(session_factory, monkeypatch)
    async with session_factory() as s:
        p = RecurringPayment(user_id=1, description="Netflix", category="Підписки", amount=24_000, day=5,
                             confirmed=True)
        s.add(p)
        await s.commit()
        pid = p.id
    cb = Cb(f"rec:{pid}:u")
    await control.on_recurring(cb, ctx)
    assert "можлива економія ~240 грн/міс" in cb.message.edits[0]
    async with session_factory() as s:
        assert (await s.get(RecurringPayment, pid)).unneeded
    for data, user in ((f"rec:{pid}:u", 2), ("rec:x:u", 1), (f"rec:{pid}:z", 1)):
        bad = Cb(data, user_id=user)
        await control.on_recurring(bad, ctx)
        assert bad.answered == ["Не знайдено"], data


async def test_analysis_falls_back_to_regular_model_when_strong_fails(session_factory, monkeypatch):
    from budget_bot.ai.client import AIError

    class Broken(FakeAI):
        async def complete(self, system, user, max_tokens=350):
            raise AIError("timeout")
    ai = FakeAI()
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    ctx.ai_strong = Broken()
    text = await control.analysis_text(ctx, 1)
    assert "Краще почекай" in text and len(ai.prompts) == 1


async def test_ask_price_question_without_amount_gets_price_range(session_factory, monkeypatch):
    ai = ScriptedAI([final("Шукай ближче до нижньої межі.")])
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    msg = Msg()
    await control.cmd_ask(msg, SimpleNamespace(args="хочу купить взуття на зиму за який ліміт можна шукать?"), ctx)
    assert "Скільки віддати за покупку" in msg.answers[0] and "💬 Шукай ближче" in msg.answers[0]
