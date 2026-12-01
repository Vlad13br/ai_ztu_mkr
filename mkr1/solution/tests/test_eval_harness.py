import json

from budget_bot.db.models import AiLog, NotificationLog, OpportunityTrack
from eval import metrics
from eval.questions import QUESTIONS, Q
from eval.run_eval import render, run_eval
from tests.agent_fakes import ScriptedAI, final, tool_call
from tests.test_coach_handlers import NOW, Rates, make_ctx


async def test_eval_marks_correct_and_wrong(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    ctx.rates = Rates()

    async def expect(box):
        return [500.0]

    qs = [Q("скільки на продукти?", expect), Q("скільки на продукти ще раз?", expect)]
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}),
                     final("На продукти пішло 500 грн."),
                     tool_call("spend_summary", {"period": "last_30d", "category": "Продукти"}),
                     final("На продукти пішло 777 грн.")])
    results = await run_eval(ai, ctx, 1, NOW, qs)
    assert [r.ok for r in results] == [True, False]
    assert results[0].steps == 1
    table = render(results, NOW)
    assert "✅" in table and "❌" in table and "1/2" in table


async def test_question_set_is_complete():
    assert len(QUESTIONS) == 25
    assert all(q.text and callable(q.expect) for q in QUESTIONS)


async def test_all_expectations_run(session_factory, monkeypatch):
    from budget_bot.agent.tools import ToolBox
    ctx = await make_ctx(session_factory, monkeypatch)
    for q in QUESTIONS:
        nums = await q.expect(ToolBox(ctx, 1, NOW))
        assert isinstance(nums, list)


async def test_metrics_counts_categorize_outcomes(session_factory):
    async with session_factory() as s:
        s.add_all([NotificationLog(user_id=1, key=k, sent_at=t) for k, t in [
            ("aicat:a:Продукти", 1), ("aicat:b:Кафе й ресторани", 1), ("aicat:c:Покупки", 1),
            ("aicat-ok:a", 10), ("aicat-ok:b", 10), ("aicat-fix:c:Одяг і взуття", 10),
            ("aicat-fix:a:Покупки", 20)]])  # пізніша зміна a не рахується
        for purpose, ok, resp, steps in [("agent_ask", True, "ok", 2), ("agent_ask", False, "guard:77", 1),
                                         ("agent_tips", True, "ok", 3)]:
            s.add(AiLog(user_id=1, created_at=5, purpose=purpose, request=json.dumps({"steps": [{}] * steps}),
                        response=resp, cost_micro_usd=2000, ok=ok))
        s.add(OpportunityTrack(user_id=1, key="k", kind="k", text="t", effort=1, target_kind="shop",
                               target_name="x", expected=100, status="verified", created_at=5, result=5000))
        await s.commit()
        m = await metrics.collect(s)
        assert (m["cat"]["suggested"], m["cat"]["ok"], m["cat"]["fix"]) == (3, 2, 1)
        assert round(m["cat"]["accuracy"], 2) == 0.67
        assert m["agent"]["agent_ask"]["guard"] == 1 and m["agent"]["agent_ask"]["avg_steps"] == 1.5
        assert m["advice"]["verified"] == 1 and m["verified_sum"] == 5000
        assert "0.67" in metrics.render(m)
        assert (await metrics.collect(s, since_ts=100))["cat"]["suggested"] == 0


async def test_empty_expectation_fails_and_negative_matches(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)

    async def empty(box):
        return []

    ai = ScriptedAI([final("Щось 12 грн")])
    results = await run_eval(ai, ctx, 1, NOW, [Q("a", empty)])
    assert [r.ok for r in results] == [False]
    assert results[0].note == "еталон порожній" and ai.calls == []


def test_has_compares_absolute_values_with_rounding():
    from eval.run_eval import _has
    assert _has([7.0], -7.43) and _has([40.0], -40.2) and not _has([9.0], -7.43)
    assert _has([1000.0], 1005.0) and not _has([1000.0], 1100.0)


async def test_metrics_since_scopes_by_suggestion_time_and_render(session_factory):
    async with session_factory() as s:
        s.add_all([NotificationLog(user_id=1, key=k, sent_at=t) for k, t in [
            ("aicat:old:Продукти", 1), ("aicat-ok:old", 500),
            ("aicat:new:Покупки", 200), ("aicat-fix:new:Одяг і взуття", 210)]])
        s.add(OpportunityTrack(user_id=1, key="k", kind="k", text="t", effort=1, target_kind="shop",
                               target_name="x", expected=100, status="verified", created_at=300, result=5000))
        await s.commit()
        m = await metrics.collect(s, since_ts=100)
        assert (m["cat"]["suggested"], m["cat"]["ok"], m["cat"]["fix"]) == (1, 0, 1)
        out = metrics.render(m)
        assert "| 50 |" in out and "Підтверджено одним натиском" in out


def test_summary_compares_models():
    from eval.run_eval import Result, summary
    rows = [("a", [Result("q1", True, 2, 3.0, 0.01), Result("q2", False, 4, 5.0, 0.03)]),
            ("b", [Result("q1", True, 1, 1.0, 0.001), Result("q2", True, 1, 1.0, 0.001)])]
    text = summary(rows)
    assert "| a | 1/2 (50%) | 3.0 | 4.0 | 0.0200 |" in text
    assert "| b | 2/2 (100%) | 1.0 | 1.0 | 0.0010 |" in text


def test_categorize_sample_covers_rare_categories():
    from types import SimpleNamespace as NS
    from eval.categorize_eval import sample
    rows = [NS(id=i, category="Продукти") for i in range(50)] + [NS(id=99, category="Спорт")]
    picked = sample(rows, 10, seed=1)
    assert len(picked) == 10 and any(r.category == "Спорт" for r in picked)
    assert sample(rows, 10, seed=1) == picked          # повторюваність


async def test_eval_accepts_no_spending_for_zero(session_factory, monkeypatch):
    ctx = await make_ctx(session_factory, monkeypatch)
    ctx.rates = Rates()

    async def zero(box):
        return [0.0]

    qs = [Q("скільки на доставку?", zero), Q("скільки на доставку ще?", zero)]
    ai = ScriptedAI([tool_call("spend_summary", {"period": "last_7d"}), final("Цього тижня витрат на доставку не було."),
                     tool_call("spend_summary", {"period": "last_7d"}), final("Доставка — у звичних межах.")])
    assert [r.ok for r in await run_eval(ai, ctx, 1, NOW, qs)] == [True, False]


async def test_peak_and_group_pick_largest_not_first():
    from eval.questions import group, peak

    class Box:
        async def call(self, name, args):
            return {"список": [{"група": "до 9:00", "грн": 100, "покупок": 9},
                               {"група": "17–22", "грн": 900, "покупок": 3},
                               {"група": "після 22:00", "грн": 50, "покупок": 1}]}
    assert await peak("hour", "last_30d")(Box()) == [900.0]
    assert await peak("amount", "last_30d", field="покупок", rank="покупок")(Box()) == [9.0]
    assert await group("hour", "last_90d", "17–22")(Box()) == [900.0]
    assert await group("hour", "last_90d", "9–12")(Box()) == []
