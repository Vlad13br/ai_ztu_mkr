from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.bot import control, insights
from budget_bot.domain.anomalies import Anomaly
from budget_bot.domain.groups import GROUPABLE, NEED
from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction
from tests.factories import client_info
from tests.test_coach_handlers import Cb, FakeAI, Msg, Rates

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 10, 18, 9, tzinfo=KYIV)


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, user_id, text, **kw):
        self.sent.append((user_id, text, kw.get("reply_markup")))


def tx(id_, when: datetime, amount, desc, category, mcc=5999, intent=None, worth=None):
    return Transaction(id=id_, account_id="acc_black", time=int(when.timestamp()), amount=amount,
                       operation_amount=amount, currency_code=980, balance=0, mcc=mcc, original_mcc=mcc,
                       hold=False, cashback=0, commission=0, description=desc, category=category, excluded=False,
                       intent=intent, worth=worth)


async def make_ctx(session_factory, monkeypatch, txs=(), ai=None):
    monkeypatch.setattr(insights, "_now", lambda ctx: NOW)
    monkeypatch.setattr(control, "_now", lambda ctx: NOW)
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.get_or_create_user(s, 2)
        await repo.upsert_accounts(s, 1, client_info())
        (await s.get(Account, "acc_black")).balance = 7_500_000
        s.add_all(list(txs))
        await s.commit()
    return SimpleNamespace(tz=KYIV, session_factory=session_factory, bot=Bot(), rates=Rates(), ai=ai or FakeAI())


USER = SimpleNamespace(id=1)


async def test_anomaly_alerts_cap_and_repeat(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    found = [Anomaly("category", c, c, 100_000, 50_000, 6) for c in ("Таксі й транспорт", "Розваги", "Спорт")]
    monkeypatch.setattr(insights, "find_anomalies", lambda *a, **kw: found)
    assert await insights.send_anomaly_alerts(ctx, USER, NOW) == 2
    assert "Знайшов відхилення" in ctx.bot.sent[0][1] and "Таксі" in ctx.bot.sent[0][1]
    assert await insights.send_anomaly_alerts(ctx, USER, NOW + timedelta(hours=2)) == 0     # ліміт дня
    assert await insights.send_anomaly_alerts(ctx, USER, NOW + timedelta(days=1)) == 1      # лише «Спорт»
    assert "Спорт" in ctx.bot.sent[-1][1]
    assert await insights.send_anomaly_alerts(ctx, USER, NOW + timedelta(days=2)) == 0      # усі свіжі
    assert await insights.send_anomaly_alerts(ctx, USER, NOW + timedelta(days=8)) == 2      # тиждень минув


async def test_anomaly_alerts_without_history(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    assert await insights.send_anomaly_alerts(ctx, USER, NOW) == 0


def _purchases():
    d = NOW - timedelta(days=4)
    return [tx("w1", d, -50_000, "Rozetka", "Покупки"), tx("w2", d, -40_000, "Comfy", "Покупки"),
            tx("w3", d, -35_000, "Intertop", "Одяг і взуття"), tx("food", d, -90_000, "Ашан", "Продукти")]


async def test_worth_questions_daily_cap_and_no_repeat(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch, _purchases())
    assert await insights.send_worth_questions(ctx, USER, NOW) == 2
    texts = [t for _, t, _ in ctx.bot.sent]
    assert "Rozetka" in texts[0] and "варта своїх грошей" in texts[0] and "Comfy" in texts[1]
    assert ctx.bot.sent[0][2].inline_keyboard[0][1].callback_data == "worth:w1:n"
    assert await insights.send_worth_questions(ctx, USER, NOW + timedelta(hours=1)) == 0
    assert await insights.send_worth_questions(ctx, USER, NOW + timedelta(days=1)) == 1
    assert "Intertop" in ctx.bot.sent[-1][1]
    assert await insights.send_worth_questions(ctx, USER, NOW + timedelta(days=2)) == 0


async def test_worth_callback(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch, _purchases())
    cb = Cb("worth:w1:n")
    await insights.on_worth(cb, ctx)
    assert "Записав: 👎 не варта" in cb.message.edits[0]
    async with session_factory() as s:
        assert (await s.get(Transaction, "w1")).worth == "no"
    for data in ("worth:w2:y", "worth:missing:y", "worth:w2:x"):
        foreign = Cb(data, user_id=2 if data == "worth:w2:y" else 1)
        await insights.on_worth(foreign, ctx)
        assert foreign.answered == ["Не знайдено"], data


async def test_groups_toggle(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    msg = Msg()
    await insights.cmd_groups(msg, ctx)
    assert "Групи витрат" in msg.answers[0]
    cb = Cb(f"grp:{GROUPABLE.index('Спорт')}")
    await insights.on_group(cb, ctx)
    async with session_factory() as s:
        assert await repo.group_overrides(s, 1) == {"Спорт": NEED}
    labels = [b.text for row in cb.message.edit_markups[0].inline_keyboard for b in row]
    assert "🧱 Спорт" in labels
    bad = Cb("grp:999")
    await insights.on_group(bad, ctx)
    assert bad.answered == ["Не знайдено"]


async def test_tips_agent_checks_lead_and_writes_cause_action(session_factory, monkeypatch):
    import json
    from tests.agent_fakes import ScriptedAI, final, tool_call
    txs = [tx("cover", NOW - timedelta(days=97), 1_000_000, "Зарплата", "Надходження")]
    i = 0
    for k in range(1, 7):
        for d in range(6):
            txs.append(tx(f"b{i}", NOW - timedelta(days=14 * k + d), -10_000, "Uklon", "Таксі й транспорт", 4121))
            i += 1
    txs += [tx(f"c{d}", NOW - timedelta(days=d), -10_000, "Uklon", "Таксі й транспорт", 4121) for d in range(10)]
    key = "save:category:Таксі й транспорт"
    ai = ScriptedAI([tool_call("breakdown", {"period": "last_30d", "by": "hour", "category": "Таксі й транспорт"}),
                     final(json.dumps({"items": [{"key": key, "verdict": "real", "cause": "поїздки щодня",
                                                  "action": "частину поїздок замінити громадським",
                                                  "saving_uah": 99_999}]}, ensure_ascii=False))])
    ctx = await make_ctx(session_factory, monkeypatch, txs, ai)
    msg = Msg()
    await control.cmd_tips(msg, ctx)
    sent = ai.messages[0][1]["content"]
    assert key in sent and '"група": "need"' in sent and "переплата_на_місяць_грн" in sent
    taxi = next(i for i, t in enumerate(msg.answers) if t.startswith("🚕 Таксі й транспорт"))
    assert "Причина: поїздки щодня." in msg.answers[taxi]
    assert "Дія: частину поїздок замінити громадським — мінус ~" in msg.answers[taxi]
    assert "99 999" not in msg.answers[taxi]                     # не з what_if → переплата зачіпки
    assert msg.markups[taxi].inline_keyboard[0][0].callback_data.startswith("op:try:")


async def test_week_shows_group_split(session_factory, monkeypatch):
    d = NOW - timedelta(days=1)
    txs = [tx("a", d, -100_000, "Ашан", "Продукти"), tx("b", d, -50_000, "Megasport", "Спорт"),
           tx("c", d, -30_000, "Rozetka", "Покупки", worth="no")]
    ai = FakeAI()
    ctx = await make_ctx(session_factory, monkeypatch, txs, ai)
    text = await control.weekly_text(ctx, 1)
    assert "🧱 Необхідне 1 000 грн · 💚 Важливе 500 грн · 🗑 Зайве 300 грн" in text
    assert '"зайве_грн": 300' in ai.prompts[0]


def _opps():
    from budget_bot.domain.opportunities import Opportunity
    return [Opportunity("save", "save:category:Кафе й ресторани", "«Кафе й ресторани»: повернешся до звичного — "
                        "збережеш ~1 200 грн/міс", 120_000, 3, "category", "Кафе й ресторани", "Кафе й ресторани"),
            Opportunity("recurring", "recurring:9", "Перевір нову регулярну оплату «Netflix» (~240 грн/міс)", 24_000,
                        1, "payment", "Netflix", ref=9),
            Opportunity("raise_savings", "raise_savings", "можна відкладати більше: +2 200 грн/міс (/save)", 220_000,
                        2, "savings")]


async def _patched_ctx(session_factory, monkeypatch, txs=(), opps=None):
    from budget_bot.bot import opportunities
    from budget_bot.domain.opportunities import rank

    async def fake(*a, **kw):
        return rank(opps if opps is not None else _opps())
    monkeypatch.setattr(opportunities, "load_opportunities", fake)
    monkeypatch.setattr(opportunities, "_now", lambda ctx: MONDAY)
    return await make_ctx(session_factory, monkeypatch, txs)


MONDAY = datetime(2026, 10, 19, 9, tzinfo=KYIV)


async def test_weekly_best_on_monday_once(session_factory, monkeypatch):
    from budget_bot.bot import opportunities
    ctx = await _patched_ctx(session_factory, monkeypatch)
    assert await opportunities.send_weekly_best(ctx, USER, MONDAY - timedelta(days=1)) == 0    # неділя
    assert await opportunities.send_weekly_best(ctx, USER, MONDAY) == 2         # до OTHERS не-зачіпок
    (_, text, kb), (_, second, kb2) = ctx.bot.sent
    assert "+2 200 грн/міс" in text and "Зусилля: низькі" in text     # 220 000 / 1.5 — найкраща
    assert "«Кафе й ресторани»" in second and "Цифри потенційні" in second
    assert [b.callback_data.split(":")[1] for b in kb.inline_keyboard[0]] == ["try", "no"]
    assert kb.inline_keyboard[0][0].callback_data != kb2.inline_keyboard[0][0].callback_data
    assert await opportunities.send_weekly_best(ctx, USER, MONDAY + timedelta(hours=2)) == 0


async def test_weekly_best_nothing_to_offer_does_not_burn_week(session_factory, monkeypatch):
    from budget_bot.bot import opportunities
    ctx = await _patched_ctx(session_factory, monkeypatch, opps=[])
    assert await opportunities.send_weekly_best(ctx, USER, MONDAY) == 0
    async with session_factory() as s:
        assert await repo.count_logs(s, 1, "opp-week:") == 0


async def test_try_then_verify_spending(session_factory, monkeypatch):
    from budget_bot.bot import opportunities
    cafe = dict(category="Кафе й ресторани", mcc=5812)
    before = [tx(f"b{i}", MONDAY - timedelta(days=5 + 30 * k), -120_000, "Aroma", **cafe) for k in range(3)
              for i in [k]]
    after = [tx("a1", MONDAY + timedelta(days=5), -50_000, "Aroma", **cafe)]
    ctx = await _patched_ctx(session_factory, monkeypatch, before + after,
                             opps=[_opps()[0]])
    await opportunities.send_weekly_best(ctx, USER, MONDAY)
    track_id = int(ctx.bot.sent[-1][2].inline_keyboard[0][0].callback_data.split(":")[2])
    cb = Cb(f"op:try:{track_id}")
    await opportunities.on_opportunity(cb, ctx)
    assert "Перевірю результат 18.11" in cb.message.edits[0]
    again = Cb(f"op:try:{track_id}")
    await opportunities.on_opportunity(again, ctx)
    assert again.answered == ["Ти вже пробуєш 💪"]
    async with session_factory() as s:
        t = await repo.get_track(s, track_id, 1)
        assert (t.status, t.baseline) == ("trying", 120_000)
    assert await opportunities.send_weekly_best(ctx, USER, MONDAY + timedelta(days=7)) == 0    # уже пробуєш
    assert await opportunities.verify_due(ctx, USER, MONDAY + timedelta(days=29)) == 0
    assert await opportunities.verify_due(ctx, USER, MONDAY + timedelta(days=30)) == 1
    text = ctx.bot.sent[-1][1]
    assert "500 грн за 30 днів проти звичних ~1 200 грн" in text and "~700 грн/міс краще" in text
    week = await opportunities.week_block(ctx, 1, MONDAY + timedelta(days=31))
    assert "Перевірено: 1, з них спрацювало 1 — ~700 грн/міс" in week[0]
    assert week[1]["перевірено_грн_на_місяць"] == 700


async def test_dismiss_hides_for_30_days_and_foreign_ids(session_factory, monkeypatch):
    from budget_bot.bot import opportunities
    ctx = await _patched_ctx(session_factory, monkeypatch, opps=[_opps()[1]])
    await opportunities.send_weekly_best(ctx, USER, MONDAY)
    track_id = int(ctx.bot.sent[-1][2].inline_keyboard[0][1].callback_data.split(":")[2])
    for data, user in ((f"op:no:{track_id}", 2), ("op:no:x", 1), (f"op:boom:{track_id}", 1)):
        bad = Cb(data, user_id=user)
        await opportunities.on_opportunity(bad, ctx)
        assert bad.answered == ["Не знайдено"], data
    await opportunities.on_opportunity(Cb(f"op:no:{track_id}"), ctx)
    assert await opportunities.advice_messages(ctx, 1, MONDAY + timedelta(days=20)) == []
    assert await opportunities.advice_messages(ctx, 1, MONDAY + timedelta(days=31)) != []


async def test_week_shows_best_without_buttons(session_factory, monkeypatch):
    from budget_bot.bot import opportunities
    monkeypatch.setattr(control, "week_block", opportunities.week_block)
    ai = FakeAI()
    ctx = await _patched_ctx(session_factory, monkeypatch)
    ctx.ai = ai
    week = await control.weekly_text(ctx, 1)
    assert "Поради тижня" in week and "у понеділковому повідомленні" in week and "op:" not in week
    assert '"найкраща_можливість"' in ai.prompts[-1]
