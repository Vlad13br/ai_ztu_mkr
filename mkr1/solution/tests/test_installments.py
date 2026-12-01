from datetime import date, datetime
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

from budget_bot.bot import commands, installments
from budget_bot.db import repo
from budget_bot.db.models import Account, RecurringPayment, Transaction
from budget_bot.domain.categories import CATEGORY_NAMES, INSTALLMENT
from budget_bot.domain.recurring import (
    RecurringCandidate, finished_installments, installment_dues, next_due_after, payments_left, upcoming_total,
)
from budget_bot.events import handle_webhook_event
from tests.factories import client_info, make_item
from tests.test_coach_handlers import Cb

KYIV = ZoneInfo("Europe/Kyiv")


def rozetka(**over):
    return NS(**{"description": "Платіж RozetkaPay", "amount": 263_333, "day": 22,
                 "first_due": "2026-10-22", "total_payments": 3, **over})


def test_dues_and_left():
    p = rozetka()
    assert installment_dues(p) == [date(2026, 10, 22), date(2026, 11, 22), date(2026, 12, 22)]
    assert payments_left(p, date(2026, 10, 22)) == 2
    assert payments_left(p, date(2026, 12, 22)) == 0
    assert installment_dues(rozetka(total_payments=0)) is None
    assert installment_dues(rozetka(total_payments=None, first_due=None)) is None


def test_short_month_due_clamped():
    assert installment_dues(rozetka(first_due="2026-01-31", day=31))[1] == date(2026, 2, 28)


def test_reserve_stops_after_last_due():
    p = rozetka()
    # період 5.12–5.02: лише грудневий строк, січневого вже немає
    assert upcoming_total([p], {}, date(2026, 12, 5), date(2027, 2, 5), date(2026, 12, 5)) == 263_333
    assert upcoming_total([p], {}, date(2027, 1, 5), date(2027, 2, 5), date(2027, 1, 5)) == 0


def test_reserve_ignores_dues_before_first():
    p = rozetka(first_due="2026-11-22")
    assert upcoming_total([p], {}, date(2026, 10, 5), date(2026, 11, 5), date(2026, 10, 5)) == 0


def test_finished_only_after_last_paid_or_late_window():
    p = rozetka()
    paid = {p.description: [(date(2026, 12, 21), 263_333)]}
    assert finished_installments([p], paid, date(2026, 12, 21)) == []          # строк ще не настав
    assert finished_installments([p], paid, date(2026, 12, 22)) == [p]
    assert finished_installments([p], {}, date(2026, 12, 30)) == []            # чекаємо оплату
    assert finished_installments([p], {}, date(2027, 1, 12)) == [p]            # вікно запізнення минуло
    assert finished_installments([rozetka(total_payments=None, first_due=None)], {}, date(2027, 5, 1)) == []


def test_next_due_after_skips_today():
    assert next_due_after(17, date(2026, 10, 17)) == date(2026, 11, 17)
    assert next_due_after(17, date(2026, 10, 16)) == date(2026, 10, 17)


def tx(id_="r1", amount=-263_333, desc="Платіж RozetkaPay", category="Інше", d=date(2026, 10, 22)):
    return Transaction(id=id_, account_id="acc_black", time=int(datetime(d.year, d.month, d.day, 11, tzinfo=KYIV).timestamp()),
                       amount=amount, operation_amount=amount, currency_code=980, balance=0, mcc=4829,
                       original_mcc=4829, hold=False, cashback=0, commission=0, description=desc,
                       category=category, excluded=False)


async def seed(s, *txs):
    await repo.get_or_create_user(s, 1)
    await repo.upsert_accounts(s, 1, client_info())
    s.add_all(txs)
    await s.commit()


class State:
    def __init__(self):
        self.state, self.data = None, {}

    async def set_state(self, st):
        self.state = st

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return self.data

    async def clear(self):
        self.state, self.data = None, {}


async def test_marking_installment_asks_term_then_sets_it(session_factory):
    async with session_factory() as s:
        await seed(s, tx())
    ctx = NS(session_factory=session_factory, tz=KYIV)
    cb = Cb(f"setcat:r1:{CATEGORY_NAMES.index(INSTALLMENT)}")
    await commands.set_category(cb, ctx)
    assert "На скільки платежів" in cb.message.answers[-1]

    cb = Cb("inst:tr1:3")
    await installments.on_term(cb, ctx, State())
    assert "3 платежі" in cb.message.edits[-1] and "22 грудня" in cb.message.edits[-1]
    async with session_factory() as s:
        p = (await repo.recurring_list(s, 1))[0]
        assert (p.description, p.amount, p.day, p.confirmed, p.first_due, p.total_payments) == \
            ("Платіж RozetkaPay", 263_333, 22, True, "2026-10-22", 3)
        # графік задав користувач — автодетект його не зсуває
        await repo.sync_recurring(s, 1, [RecurringCandidate("Платіж RozetkaPay", INSTALLMENT, 300_000, 25)])
        assert (p.amount, p.day) == (263_333, 22)

    # наступний платіж тієї ж розстрочки — вже не питаємо
    cb = Cb(f"setcat:r1:{CATEGORY_NAMES.index(INSTALLMENT)}")
    await commands.set_category(cb, ctx)
    assert cb.message.answers == []


async def test_other_count_via_text_and_foreign_tx(session_factory):
    async with session_factory() as s:
        await seed(s, tx(category=INSTALLMENT))
    ctx = NS(session_factory=session_factory, tz=KYIV)
    state = State()
    await installments.on_term(Cb("inst:tr1:x"), ctx, state)
    msg = Cb("").message
    msg.text = "abc"
    await installments.got_term(msg, ctx, state)
    assert "числом" in msg.answers[-1] and state.data["ref"] == "tr1"
    msg.text = "18"
    await installments.got_term(msg, ctx, state)
    assert "18 платежів" in msg.answers[-1] and state.state is None

    cb = Cb("inst:tr1:3", user_id=2)
    await installments.on_term(cb, ctx, State())
    assert cb.answered == ["Не знайдено"]


async def test_recurring_remaining_term(session_factory):
    async with session_factory() as s:
        await seed(s)
        s.add(RecurringPayment(user_id=1, description="Андрій", category=INSTALLMENT, amount=772_000, day=17,
                               confirmed=True))
        await s.commit()
        pid = (await repo.recurring_list(s, 1))[0].id
    ctx = NS(session_factory=session_factory, tz=KYIV)
    cb = Cb(f"inst:p{pid}:2")
    await installments.on_term(cb, ctx, State())
    async with session_factory() as s:
        p = await s.get(RecurringPayment, pid)
        first = date.fromisoformat(p.first_due)
        assert p.total_payments == 2 and first.day == 17 and first > datetime.now(KYIV).date()


async def test_close_finished_notifies_once(session_factory):
    async with session_factory() as s:
        await seed(s)
        s.add(RecurringPayment(user_id=1, description="Платіж RozetkaPay", category=INSTALLMENT, amount=263_333,
                               day=22, confirmed=True, first_due="2026-06-22", total_payments=3))
        await s.commit()
    sent = []

    async def send_message(uid, text, **kw):
        sent.append(text)
    ctx = NS(session_factory=session_factory, tz=KYIV, bot=NS(send_message=send_message))
    await installments.close_finished(ctx, 1)
    await installments.close_finished(ctx, 1)
    assert len(sent) == 1 and "виплачено" in sent[0]
    async with session_factory() as s:
        assert await repo.confirmed_recurring(s, 1) == []


async def test_balance_drift_triggers_accounts_refresh(session_factory):
    async with session_factory() as s:
        user = await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        acc = await s.get(Account, "acc_black")
        acc.balance, acc.balance_at = 1_000_000, 1_000
        await s.commit()
        secret = user.webhook_secret
    drifts = []

    async def notify(*a):
        pass

    async def on_drift(u):
        drifts.append(u.id)
    # звичайна покупка: 10 000 − 250 = 9 750
    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="a", time=2_000, amount=-25_000, balance=975_000), on_balance_drift=on_drift)
    assert drifts == []
    # банк додав 50 000 ліміту — баланс у транзакції «не сходиться»
    await handle_webhook_event(session_factory, notify, secret, "acc_black",
                               make_item(id="b", time=3_000, amount=-25_000, balance=5_950_000), on_balance_drift=on_drift)
    assert drifts == [1]
