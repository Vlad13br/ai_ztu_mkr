from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.db import repo
from budget_bot.db.models import Transaction
from tests.factories import client_info

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 10, 20, 12, tzinfo=KYIV)


def payment(id_, desc, confirmed):
    return SimpleNamespace(id=id_, description=desc, category="Розстрочка", amount=772_000, day=17,
                           confirmed=confirmed)


def test_recurring_keyboard_with_confirmed_first_does_not_crash():
    from budget_bot.bot.keyboards import recurring_keyboard
    data = [b.callback_data for row in recurring_keyboard([payment(1, "Андрій", True),
                                                            payment(2, "Netflix", None)]).inline_keyboard
            for b in row]
    assert data == ["rec:1:0", "rec:1:u", "instq:1", "rec:2:1", "rec:2:0", "rec:2:u"]  # ⏳ — розстрочка без терміну


def tx(id_, amount, desc, category, minute, mcc=5411):
    return Transaction(id=id_, account_id="acc_black", time=int(NOW.timestamp()) - 3600 + minute * 60,
                       amount=amount, operation_amount=amount, currency_code=980, balance=0, mcc=mcc,
                       original_mcc=mcc, hold=False, cashback=0, commission=0, description=desc,
                       category=category, excluded=False)


async def ask(session_factory, t):
    from budget_bot.alerts import question_for
    from budget_bot.domain.forecast import pay_period
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        period = pay_period(NOW.date(), [], 5)
        signals = await question_for(s, u, t, NOW, period)
        await s.commit()
        return signals


async def test_pace_signal_only_once_per_category_per_day(session_factory):
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.payday = 5
        await repo.upsert_accounts(s, 1, client_info())
        await repo.set_limit(s, 1, "Продукти", 950_000)
        s.add_all([tx("p0", -750_000, "Ашан", "Продукти", 0), tx("p1", -50_000, "Ашан", "Продукти", 10),
                   tx("p2", -50_000, "Сільпо", "Продукти", 20)])
        await s.commit()
        t1, t2 = await s.get(Transaction, "p1"), await s.get(Transaction, "p2")
    first = await ask(session_factory, t1)
    second = await ask(session_factory, t2)
    assert first and any(sig.kind in ("pace", "limit") for sig in first)
    assert not second or all(sig.kind not in ("pace", "limit") for sig in second)


async def test_no_intent_question_when_category_is_asked(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        for i in range(25):
            s.add(tx(f"h{i}", -10_000, "Ашан", "Продукти", -i * 2000))
        t = tx("o1", -45_000, "PHOTOSTUDIO X", "Інше", 30, mcc=7221)
        s.add(t)
        await s.commit()
    assert await ask(session_factory, t) is None


def test_report_current_month_compares_prorated():
    from budget_bot.bot.texts import format_report
    from budget_bot.domain.analytics import TxRow, build_report
    rep = build_report(2026, 10, [TxRow(0, -1_400_000, "Продукти", "X", 0)],
                       [[TxRow(0, -5_000_000, "Продукти", "X", 0)]])
    text = format_report(rep, month_progress=11 / 31)
    assert "↓72%" not in text and "триває" in text


async def test_ask_without_amount_uses_general_purpose(session_factory, monkeypatch):
    from budget_bot.bot import control
    from tests.agent_fakes import ScriptedAI, final
    ai = ScriptedAI([final("Порада")])

    class Rates:
        async def get(self):
            return 40.0
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await s.commit()
    monkeypatch.setattr(control, "_now", lambda ctx: NOW)
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=ai, rates=Rates())

    class Msg:
        from_user, chat = SimpleNamespace(id=1), SimpleNamespace(id=1)
        bot = SimpleNamespace(send_chat_action=None)
        out = []

        async def answer(self, text, **kw):
            self.out.append(text)
    await control.cmd_ask(Msg(), SimpleNamespace(args="як мені менше витрачати?"), ctx)
    from budget_bot.agent.prompts import ASK_TASK
    assert ASK_TASK in ai.messages[0][0]["content"] and "так / так, але" not in ai.messages[0][0]["content"]


async def test_recategorized_p2p_not_asked_in_live_path(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        for i in range(25):
            s.add(tx(f"h{i}", -10_000, "Ашан", "Продукти", -i * 2000))
        t = tx("v1", -900_000, "Viktoriia S.", "Кафе й ресторани", 30, mcc=4829)
        s.add(t)
        await s.commit()
    assert await ask(session_factory, t) is None


def test_taxes_are_fully_excluded_everywhere():
    from datetime import date
    from budget_bot.domain.analysis import build_month_analysis
    from budget_bot.domain.analytics import TxRow, build_report
    from budget_bot.domain.categories import TAXES, is_excluded
    from budget_bot.domain.chart_data import monthly_stacks
    from budget_bot.domain.recurring import detect_recurring
    assert is_excluded(TAXES)
    tax = lambda m: TxRow(time=int(datetime(2026, m, 13, 12, tzinfo=KYIV).timestamp()), amount=-190_200,  # noqa: E731
                          category=TAXES, description="ГУ ДПС", cashback=0)
    food = TxRow(time=int(datetime(2026, 9, 5, 12, tzinfo=KYIV).timestamp()), amount=-50_000, category="Продукти",
                 description="Ашан", cashback=0)
    rows = [tax(9), food]
    assert build_report(2026, 9, rows, []).total_spent == 50_000
    assert "Податки" not in monthly_stacks([((2026, 9), rows)])[1]
    assert detect_recurring([tax(7), tax(8), tax(9)], date(2026, 10, 11), KYIV) == []
    f = build_month_analysis(rows, [], {}, 0, (date(2026, 9, 1), date(2026, 10, 1)), None, 0, (0, 0), KYIV)
    assert f["витрачено_грн"] == 500 and "податки_грн" not in f and "ГУ ДПС" not in str(f)


def own_tx(id_, desc, amount=-250_000, counter=None):
    t = tx(id_, amount, desc, "Між своїми рахунками", 50, mcc=4829)
    t.excluded, t.counter_name = True, counter
    return t


def test_internal_vs_external_own_transfers():
    from budget_bot.alerts import needs_own_transfer_question
    assert needs_own_transfer_question(own_tx("a", "Переказ на картку", counter="Петренко Іван"))
    assert needs_own_transfer_question(own_tx("b", "Ivan P."))
    for internal in ("На чорну картку", "З гривневого рахунку ФОП", "Переказ між власними рахунками"):
        assert not needs_own_transfer_question(own_tx("c", internal))
    assert not needs_own_transfer_question(own_tx("d", "Від: Ivan Petrenko", amount=16_000))
    t = own_tx("e", "Переказ на картку")
    t.mark = "manual"
    assert not needs_own_transfer_question(t)


def test_own_transfer_keyboard_and_text():
    from budget_bot.bot.keyboards import own_transfer_keyboard
    from budget_bot.bot.texts import format_own_transfer_question
    data = [b.callback_data for row in own_transfer_keyboard("t1").inline_keyboard for b in row]
    assert data[0] == "own:t1" and any(d.startswith("setcat:t1:") for d in data)
    text = format_own_transfer_question(own_tx("t1", "Переказ на картку"))
    assert "2 500 грн" in text and "На що" in text


async def test_external_own_transfer_asks_and_choice_counts_as_spending(session_factory):
    from budget_bot.alerts import make_after_ingest
    from budget_bot.bot import commands
    from budget_bot.db.models import Account
    sent = []

    async def send(chat_id, text, **kw):
        sent.append((text, kw.get("reply_markup")))

    class Rates:
        async def get(self):
            return 40.0
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        t = own_tx("ex1", "Переказ на картку", counter="Петренко Іван")
        s.add(t)
        await s.commit()
        acc = await s.get(Account, "acc_black")
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, bot=SimpleNamespace(send_message=send),
                          rates=Rates())
    await make_after_ingest(ctx, now=lambda: NOW)(u, acc, t)
    assert len(sent) == 1 and "own:ex1" in str(sent[0][1])

    class Cb:
        def __init__(self, data):
            self.data, self.from_user, self.answers = data, SimpleNamespace(id=1), []
            self.message = SimpleNamespace(edit_text=self._edit, edit_reply_markup=self._edit)
            self.markups = []

        async def _edit(self, *a, reply_markup=None, **kw):
            self.markups.append(reply_markup)

        async def answer(self, text="", **kw):
            self.answers.append(text)
    from budget_bot.domain.categories import CATEGORY_NAMES
    cb = Cb(f"setcat:ex1:{CATEGORY_NAMES.index('Комуналка й звʼязок')}")
    await commands.set_category(cb, ctx)
    async with session_factory() as s:
        saved = await s.get(Transaction, "ex1")
        assert saved.category == "Комуналка й звʼязок" and saved.excluded is False
    assert "catall" not in str(cb.markups[-1])       # «запамʼятати» для переказу собі не пропонуємо
    cb2 = Cb("own:ex1")
    await commands.on_own_transfer(cb2, ctx)
    async with session_factory() as s:
        saved = await s.get(Transaction, "ex1")
        assert saved.category == "Між своїми рахунками" and saved.excluded is True and saved.mark == "manual"


def test_fop_transfers_never_asked():
    from types import SimpleNamespace as NS
    from budget_bot.alerts import needs_own_transfer_question
    t = own_tx("f1", "Переказ на картку", counter="Петренко Іван")
    assert not needs_own_transfer_question(t, NS(type="fop"))
    assert needs_own_transfer_question(own_tx("b1", "Ivan P."), NS(type="black"))


async def test_old_buttons_do_not_touch_fop_transfers(session_factory):
    from budget_bot.bot import commands
    from budget_bot.domain.categories import CATEGORY_NAMES
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info(accounts=[
            {"id": "acc_fop", "balance": 0, "creditLimit": 0, "type": "fop", "currencyCode": 980,
             "maskedPan": ["5375****1111"]}]))
        t = own_tx("fx", "Переказ на картку")
        t.account_id = "acc_fop"
        s.add(t)
        await s.commit()
    answers = []

    async def answer(text="", **kw):
        answers.append(text)

    async def edit(*a, **kw):
        pass
    ctx = SimpleNamespace(session_factory=session_factory)
    cb = SimpleNamespace(data=f"setcat:fx:{CATEGORY_NAMES.index('Продукти')}", from_user=SimpleNamespace(id=1),
                         answer=answer, message=SimpleNamespace(edit_text=edit, edit_reply_markup=edit))
    await commands.set_category(cb, ctx)
    async with session_factory() as s:
        assert (await s.get(Transaction, "fx")).category == "Між своїми рахунками"
    assert "ФОП" in answers[-1]
