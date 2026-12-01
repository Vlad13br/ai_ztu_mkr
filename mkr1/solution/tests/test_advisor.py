"""Порадник: агент перевіряє зачіпки й пише «причина → дія → економія»."""
import json

from sqlalchemy import select

from budget_bot.agent import advisor
from budget_bot.agent.advisor import Advice, advice_saving, advise
from budget_bot.agent.tools import ToolBox
from budget_bot.bot import opportunities
from budget_bot.bot.opportunities import advice_messages
from budget_bot.bot.texts import format_advice
from budget_bot.db import repo
from budget_bot.db.models import AiLog
from budget_bot.domain.leads import Lead
from tests.agent_fakes import ScriptedAI, final
from tests.test_coach_handlers import NOW, Msg, make_ctx

LEAD_A = "save:category:Покупки"
LEAD_B = "save:category:Таксі й транспорт"
LEAD_C = "save:shop:Кафе й ресторани:aroma"
lead_a = Lead(LEAD_A, "category", "Покупки", "Покупки", "value", 300_000, 3,
              {"за_14_днів_грн": 3000, "звично_грн": 1600, "зростання_відсотків": 88, "покупок": 2})
lead_b = Lead(LEAD_B, "category", "Таксі й транспорт", "Таксі й транспорт", "need", 140_000, 3,
              {"за_14_днів_грн": 1900, "звично_грн": 1250, "зростання_відсотків": 52, "покупок": 18})
lead_c = Lead(LEAD_C, "shop", "Aroma", "Кафе й ресторани", "value", 90_000, 3,
              {"за_14_днів_грн": 1100, "звично_грн": 680, "зростання_відсотків": 62, "покупок": 9})
lead_taxi = Lead(LEAD_B, "category", "Таксі й транспорт", "Таксі й транспорт", "need", 300_000, 3,
                 {"за_14_днів_грн": 2400, "звично_грн": 1000, "зростання_відсотків": 140, "покупок": 18})


async def setup(session_factory, monkeypatch, script, leads=(lead_a, lead_b, lead_c)):
    ai = ScriptedAI(script)
    ctx = await make_ctx(session_factory, monkeypatch, ai)
    ctx.advice_cache = {}

    async def fake_leads(self, limit=5):
        return list(leads)[:limit] if limit else list(leads)
    monkeypatch.setattr(ToolBox, "load_leads", fake_leads)
    return ctx, ai


def items(*rows):
    return final(json.dumps({"items": list(rows)}, ensure_ascii=False))


async def test_noise_lead_is_dropped_and_next_takes_place(session_factory, monkeypatch):
    ctx, ai = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_A, "verdict": "noise", "reason": "одна покупка техніки"},
        {"key": LEAD_B, "verdict": "real", "cause": "14 з 18 поїздок до 9:00", "action": "виходити раніше",
         "saving_uah": 1400})])
    advices = await advise(ctx, 1, NOW)
    assert ai.calls[0]["tool_choice"] == "required"   # без перевірки інструментами причин не знайти
    keys = [a.lead.key for a in advices]
    assert keys[:1] == [LEAD_B] and LEAD_A not in keys
    assert advices[0].cause == "14 з 18 поїздок до 9:00" and advices[0].saving == 140_000
    assert keys == [LEAD_B, LEAD_C] and advices[1].cause is None     # про C агент нічого не сказав → шаблон


async def test_unverified_saving_falls_back_to_lead_amount(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_B, "verdict": "real", "cause": "18 поїздок", "action": "виходити раніше",
         "saving_uah": 5000})])
    advices = await advise(ctx, 1, NOW)
    b = next(a for a in advices if a.lead.key == LEAD_B)
    assert b.saving == lead_b.amount and b.cause == "18 поїздок"


def wi(month, days=30, spent=2000):
    return {"економія_на_місяць_грн": month, "економія_за_період_грн": month * (days or 30) // 30,
            "грн_у_бакеті": spent, "днів_у_періоді": days}


def test_saving_accepted_only_from_what_if_month_or_lead():
    taxi_args = json.dumps({"period": "last_30d", "category": "Таксі й транспорт", "hour": "ранок", "share": 0.5})
    steps = [{"tool": "what_if", "args": taxi_args, "result": wi(900) | {"економія_за_період_грн": 450}},
             {"tool": "spend_summary", "args": "{}", "result": {"сума_грн": 777}}]
    assert advice_saving(900, lead_b, steps) == 90_000
    assert advice_saving(1400, lead_b, steps) == 140_000                 # = переплата зачіпки
    assert advice_saving(450, lead_b, steps) == lead_b.amount            # за період, не на місяць
    assert advice_saving(777, lead_b, steps) == lead_b.amount            # не з what_if
    assert advice_saving("900", lead_b, steps) == lead_b.amount
    assert advice_saving(True, lead_b, steps) == lead_b.amount
    assert advice_saving(None, lead_b, steps) == lead_b.amount


def step(args, month, **kw):
    return [{"tool": "what_if", "args": json.dumps(args, ensure_ascii=False), "result": wi(month, **kw)}]


def test_what_if_saving_must_belong_to_the_lead():
    cafe = step({"period": "last_30d", "category": "Кафе й ресторани", "share": 0.5}, 900)
    assert advice_saving(900, lead_b, cafe) == lead_b.amount             # what_if іншої категорії
    assert advice_saving(900, lead_b, step({"period": "last_30d", "share": 0.5}, 900)) == lead_b.amount
    aroma = step({"period": "last_30d", "shop": "aroma", "share": 0.3}, 300)
    assert advice_saving(300, lead_c, aroma) == 30_000
    assert advice_saving(300, lead_c, step({"period": "last_30d", "shop": "Lviv", "share": 0.3}, 300)) == lead_c.amount
    assert advice_saving(300, lead_c, step({"period": "last_30d", "category": "Кафе й ресторани", "share": 0.3},
                                           300)) == lead_c.amount      # уся категорія ≠ магазин
    assert advice_saving(900, lead_b, [{"tool": "what_if", "args": "не json",
                                        "result": wi(900)}]) == lead_b.amount


def test_small_and_weekend_leads_always_use_lead_amount():
    small = Lead("save:small:Дрібні покупки", "small", "Дрібні покупки", None, "value", 80_000, 3, {})
    weekend = Lead("save:weekend:Вихідні", "weekend", "Вихідні", None, "value", 70_000, 3, {})
    # what_if без фільтра — це частка ВСІХ витрат, а не дрібниць чи вихідних
    assert advice_saving(250, small, step({"period": "last_30d", "share": 0.5}, 250)) == small.amount
    assert advice_saving(250, weekend, step({"period": "last_30d", "weekday": "сб", "share": 0.5}, 250)) == weekend.amount
    assert advice_saving(300, small, step({"period": "last_30d", "shop": "aroma", "share": 0.3}, 300)) == small.amount


def test_category_lead_rejects_shop_narrowed_what_if():
    narrowed = step({"period": "last_30d", "category": "Таксі й транспорт", "shop": "Uklon", "share": 0.5}, 900)
    assert advice_saving(900, lead_b, narrowed) == lead_b.amount


def test_short_period_what_if_is_rejected():
    args = {"period": "this_week", "category": "Таксі й транспорт", "share": 1.0}
    # 2 дні тижня ×15 → «на місяць» роздуто; приймаємо лише період ≥ 28 днів
    assert advice_saving(2100, lead_b, step(args, 2100, days=2, spent=140)) == lead_b.amount
    assert advice_saving(900, lead_b, step(args | {"period": "this_month"}, 900, days=27, spent=810)) == lead_b.amount
    assert advice_saving(900, lead_b, step(args | {"period": "this_month"}, 900, days=28, spent=900)) == 90_000
    assert advice_saving(900, lead_b, step(args, 900, days=None, spent=900)) == lead_b.amount   # немає періоду


def test_what_if_saving_is_capped_at_monthly_spend():
    args = {"period": "last_month", "category": "Таксі й транспорт", "share": 1.0}
    # 28-денний місяць: ×30/28 дає більше, ніж витрачено → не більше витраченого
    assert advice_saving(1071, lead_b, step(args, 1071, days=28, spent=1000)) == 100_000
    # 90 днів: не більше середніх витрат за 30 днів
    assert advice_saving(1200, lead_b, step(args | {"period": "last_90d"}, 1200, days=90, spent=3000)) == 100_000


async def test_invented_number_in_cause_gives_template(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_B, "verdict": "real", "cause": "37 поїздок до 9:00", "action": "виходити раніше",
         "saving_uah": 1400})])
    advices = await advise(ctx, 1, NOW)
    b = next(a for a in advices if a.lead.key == LEAD_B)
    assert b.cause is None and b.action is None


async def test_no_cause_gives_template(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items({"key": LEAD_A, "verdict": "no_cause"})])
    advices = await advise(ctx, 1, NOW)
    assert [a.lead.key for a in advices] == [LEAD_A, LEAD_B, LEAD_C] and all(a.cause is None for a in advices)


async def test_bad_json_gives_templates(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [final("не JSON")])
    advices = await advise(ctx, 1, NOW)
    assert [a.lead.key for a in advices] == [LEAD_A, LEAD_B, LEAD_C]
    assert all(a.cause is None and a.saving == a.lead.amount for a in advices)


async def test_ai_disabled_gives_templates_without_calls(session_factory, monkeypatch):
    ctx, ai = await setup(session_factory, monkeypatch, [])
    ai.enabled = False
    advices = await advise(ctx, 1, NOW)
    assert len(advices) == 3 and ai.messages == []


async def test_advice_is_cached_for_a_day_and_logged(session_factory, monkeypatch):
    ctx, ai = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_A, "verdict": "noise", "reason": "одна покупка техніки"})])
    first = await advise(ctx, 1, NOW)
    assert await advise(ctx, 1, NOW) == first and len(ai.messages) == 1
    sent = ai.messages[0][1]["content"]
    assert LEAD_A in sent and "переплата_на_місяць_грн" in sent
    async with session_factory() as s:
        logs = list((await s.execute(select(AiLog))).scalars())
    assert [l.purpose for l in logs] == ["agent_tips"] and "одна покупка техніки" in logs[0].response


async def test_blocked_leads_are_not_sent_to_agent(session_factory, monkeypatch):
    ctx, ai = await setup(session_factory, monkeypatch, [items()])
    async with session_factory() as s:
        track = await repo.upsert_found(s, 1, opportunities.lead_opportunity(lead_a, "x", 1), 0)
        track.status, track.started_at = "trying", int(NOW.timestamp())
        await s.commit()
    advices = await advise(ctx, 1, NOW)
    assert LEAD_A not in ai.messages[0][1]["content"] and [a.lead.key for a in advices] == [LEAD_B, LEAD_C]


async def test_each_advice_has_own_buttons_and_track(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_A, "verdict": "noise", "reason": "разова"},
        {"key": LEAD_B, "verdict": "real", "cause": "18 поїздок", "action": "виходити раніше", "saving_uah": 1400},
        {"key": LEAD_C, "verdict": "no_cause"})])

    async def no_opps(*a, **kw):
        return []
    monkeypatch.setattr(opportunities, "load_opportunities", no_opps)
    msgs = await advice_messages(ctx, 1, NOW)
    assert len(msgs) == 2 and all(kb is not None for _, kb in msgs[:2])
    assert "Причина: 18 поїздок." in msgs[0][0]
    async with session_factory() as s:
        tracks = await repo.opportunity_tracks(s, 1)
    assert len(tracks) == 2 and {t.key for t in tracks} == {LEAD_B, LEAD_C}
    ids = {kb.inline_keyboard[0][0].callback_data.split(":")[2] for _, kb in msgs}
    assert len(ids) == 2


async def test_week_block_shows_advice_without_tracking(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items()])
    text, _ = await opportunities.week_block(ctx, 1, NOW)
    assert "Поради тижня" in text and "Повернешся до звичного" in text
    async with session_factory() as s:
        assert await repo.opportunity_tracks(s, 1) == []


async def test_new_payment_notes_are_last_message_even_without_advice(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [], leads=())

    async def no_opps(*a, **kw):
        return []

    async def notes(*a, **kw):
        return ["🆕 Новий регулярний платіж «Netflix» (~240 грн/міс) — познач у /recurring"]
    monkeypatch.setattr(opportunities, "load_opportunities", no_opps)
    monkeypatch.setattr(opportunities, "load_new_notes", notes)
    msgs = await advice_messages(ctx, 1, NOW)
    assert msgs == [("🆕 Новий регулярний платіж «Netflix» (~240 грн/міс) — познач у /recurring", None)]


def test_format_advice_matches_spec():
    assert format_advice(Advice(lead_taxi, "14 з 18 поїздок — до 9:00 у будні", "виїжджати раніше громадським",
                                90_000)) == (
        "🚕 Таксі й транспорт: +1 400 грн за 2 тижні\nПричина: 14 з 18 поїздок — до 9:00 у будні.\n"
        "Дія: виїжджати раніше громадським — мінус ~900 грн/міс.")


def test_format_advice_template_and_escape():
    text = format_advice(Advice(lead_taxi, None, None, 300_000))
    assert text.startswith("🚕 Таксі й транспорт: +1 400 грн за 2 тижні\n")
    assert text == "🚕 Таксі й транспорт: +1 400 грн за 2 тижні\nПовернешся до звичного — збережеш ~3 000 грн/міс."
    assert text.count("Таксі") == 1
    shop = Lead("save:shop:x:y", "shop", "<b>Shop</b>", None, "value", 50_000, 3, {"покупок": 3})
    text = format_advice(Advice(shop, "<i>", "a & b", 50_000))
    assert "&lt;b&gt;Shop" in text and "&lt;i&gt;" in text and "a &amp; b" in text and "+500 грн/міс" in text


def test_advisor_does_not_import_control():
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(advisor))
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all("control" not in (getattr(n, "module", "") or "") for n in top)


async def test_json_with_service_numbers_passes_field_check(session_factory, monkeypatch):
    # saving_uah=5000 не з інструментів: guard циклу відхилив би весь JSON, але поля перевіряємо самі
    ctx, _ = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_C, "verdict": "real", "cause": "9 покупок за 2 тижні", "action": "брати каву з собою",
         "saving_uah": 5000})])
    advices = await advise(ctx, 1, NOW)
    c = next(a for a in advices if a.lead.key == LEAD_C)
    assert c.cause == "9 покупок за 2 тижні" and c.saving == lead_c.amount
    async with session_factory() as s:
        log = (await s.execute(select(AiLog))).scalar_one()
    assert log.ok and '"saving_uah": 5000' in log.response


async def test_ai_error_is_not_cached(session_factory, monkeypatch):
    from budget_bot.ai.client import AIError
    ctx, ai = await setup(session_factory, monkeypatch, [AIError("timeout"), items(
        {"key": LEAD_B, "verdict": "real", "cause": "18 поїздок", "action": "виходити раніше", "saving_uah": 1400})])
    first = await advise(ctx, 1, NOW)
    assert all(a.cause is None for a in first) and ctx.advice_cache == {}
    second = await advise(ctx, 1, NOW)
    assert next(a for a in second if a.lead.key == LEAD_B).cause == "18 поїздок"
    assert ctx.advice_cache and len(ai.messages) == 2


async def test_guard_rejected_run_is_logged_ok_with_downgrade_note(session_factory, monkeypatch):
    ctx, _ = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_B, "verdict": "real", "cause": "18 поїздок", "action": "виходити раніше", "saving_uah": 5000},
        {"key": LEAD_C, "verdict": "real", "cause": "37 кав", "action": "брати каву з собою", "saving_uah": 900})])
    advices = {a.lead.key: a for a in await advise(ctx, 1, NOW)}
    assert advices[LEAD_B].cause == "18 поїздок" and advices[LEAD_C].cause is None
    async with session_factory() as s:
        log = (await s.execute(select(AiLog))).scalar_one()
    assert log.ok and '"saving_uah": 5000' in log.response
    assert f"[перевірка] {LEAD_C}: guard 37" in log.response


async def test_interactive_deadline_and_morning_warmup(session_factory, monkeypatch):
    from types import SimpleNamespace
    from budget_bot.bot import control
    ctx, ai = await setup(session_factory, monkeypatch, [items(), items()])
    await control.cmd_tips(Msg(), ctx)
    assert ai.calls[0]["deadline"] == 30                                  # холодний кеш у /tips — не довше 30 с
    ctx.advice_cache.clear()
    assert await opportunities.warm_advice(ctx, SimpleNamespace(id=1), NOW) == 3
    assert ai.calls[1]["deadline"] == 90 and (1, NOW.date()) in ctx.advice_cache


async def test_monday_sends_agent_advice_with_buttons(session_factory, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace
    monday = NOW + timedelta(days=(7 - NOW.weekday()) % 7 or 7)
    ctx, ai = await setup(session_factory, monkeypatch, [items(
        {"key": LEAD_A, "verdict": "noise", "reason": "разова"},
        {"key": LEAD_B, "verdict": "real", "cause": "18 поїздок", "action": "виходити раніше", "saving_uah": 1400},
        {"key": LEAD_C, "verdict": "no_cause"})])
    sent = []

    async def send_message(user_id, text, reply_markup=None):
        sent.append((text, reply_markup))
    ctx.bot = SimpleNamespace(send_message=send_message)

    async def no_opps(*a, **kw):
        return []
    monkeypatch.setattr(opportunities, "load_opportunities", no_opps)
    assert await opportunities.send_weekly_best(ctx, SimpleNamespace(id=1), monday) == 2
    assert ai.calls[0]["deadline"] == 90
    assert sent[0][0].startswith("🚕 Таксі й транспорт") and "Дія: виходити раніше — мінус ~1 400 грн/міс." in sent[0][0]
    assert all(kb is not None for _, kb in sent)
    assert await opportunities.send_weekly_best(ctx, SimpleNamespace(id=1), monday) == 0
