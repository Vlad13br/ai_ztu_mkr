import json

from budget_bot.agent.tools import TOOL_SCHEMAS, ToolBox
from tests.test_coach_handlers import NOW, make_ctx


async def test_unknown_tool_and_bad_args_return_error(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    assert "помилка" in await box.call("drop_tables", "{}")
    bad = await box.call("spend_summary", '{"period": "this_month", "category": "Космос"}')
    assert "помилка" in bad and "Продукти" in bad["дозволено"]
    assert "помилка" in await box.call("top", "not json")


async def test_bad_period_returns_error(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    r = await box.call("spend_summary", '{"period": "вчора"}')
    assert "помилка" in r and "last_30d" in r["дозволено"]


async def test_numbers_collected_for_guard(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    r = await box.call("spend_summary", '{"period": "last_30d", "category": "Продукти"}')
    assert r["грн"] == 500 and 500 in box.numbers
    assert 30 in box.numbers   # «за 30 днів» з запитаного періоду last_30d — не вигадана цифра


async def test_numeric_args_are_not_facts(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    await box.call("spend_summary", '{"period": "last_30d", "category": "Продукти", "limit": 777}')
    assert 777 not in box.numbers


async def test_list_purchases_hides_names(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    r = await box.call("list_purchases", '{"period": "last_30d"}')
    assert "Viktoriia" not in json.dumps(r, ensure_ascii=False)


async def test_all_tools_run(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    calls = {
        "compare_periods": {"period_a": "last_week", "period_b": "this_week"},
        "breakdown": {"period": "last_30d", "by": "shop"},
        "top": {"period": "last_30d", "by": "category", "n": 3},
        "what_if": {"period": "last_30d", "share": 0.5},
        "budget_status": {},
        "purchase_verdict": {"amount_uah": 300},
        "leads": {},
    }
    assert {t["function"]["name"] for t in TOOL_SCHEMAS} == set(calls) | {"spend_summary", "list_purchases"}
    out = {}
    for name, args in calls.items():
        out[name] = await box.call(name, json.dumps(args))
        assert "помилка" not in out[name], (name, out[name])
    assert out["top"]["список"][0] == {"група": "Продукти", "грн": 500, "покупок": 1, "частка_відсотків": 81}
    assert out["purchase_verdict"]["сума_покупки_грн"] == 300
    assert "днів_до_зарплати" in out["budget_status"]
    assert out["breakdown"]["список"][0]["грн"] == 500


async def _err(box, name, args):
    r = await box.call(name, json.dumps(args))
    assert "помилка" in r and "дозволено" in r, (name, args, r)


async def test_invalid_args_never_raise(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    await _err(box, "what_if", {"period": "last_30d"})
    await _err(box, "what_if", {"period": "last_30d", "share": True})
    await _err(box, "purchase_verdict", {})
    await _err(box, "purchase_verdict", {"amount_uah": 1e999})
    await _err(box, "purchase_verdict", {"amount_uah": "100"})
    await _err(box, "spend_summary", {"period": "last_30d", "shop": 5})
    await _err(box, "spend_summary", {"period": "last_30d", "shop": {"a": 1}})
    await _err(box, "top", {"period": "last_30d", "by": "shop", "n": "x"})
    await _err(box, "top", {"period": "last_30d", "by": "shop", "n": 500})
    await _err(box, "top", {"period": "last_30d", "by": "shop", "n": 1e999})
    await _err(box, "breakdown", {"period": "last_30d", "by": "planet"})
    await _err(box, "spend_summary", {})
    assert "помилка" in await box.call("top", "[1]")


async def test_p2p_names_hidden_everywhere(session_factory, monkeypatch):
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    for name, args in [("spend_summary", {"shop": "Viktoriia S."}), ("top", {"by": "shop"}),
                       ("breakdown", {"by": "shop"}), ("list_purchases", {}),
                       ("compare_periods", {"period_a": "last_30d", "period_b": "last_30d", "shop": "Viktoriia S."})]:
        args = {"period": "last_30d", **args}
        r = await box.call(name, json.dumps(args))
        assert "Viktoriia" not in json.dumps(r, ensure_ascii=False), name
    r = await box.call("spend_summary", '{"period": "last_30d", "shop": "Viktoriia S."}')
    assert r["грн"] == 0
    r = await box.call("spend_summary", '{"period": "last_30d", "shop": "переказ людині"}')
    assert r["грн"] == 120


async def test_data_loaded_once(session_factory, monkeypatch):
    from budget_bot.db import repo
    box = ToolBox(await make_ctx(session_factory, monkeypatch), 1, NOW)
    n = 0
    orig = repo.fixed_descriptions

    async def counted(*a, **kw):
        nonlocal n
        n += 1
        return await orig(*a, **kw)
    monkeypatch.setattr(repo, "fixed_descriptions", counted)
    for _ in range(3):
        await box.call("spend_summary", '{"period": "last_30d"}')
        await box.call("top", '{"period": "last_30d", "by": "shop"}')
    assert n == 1


def test_numbers_in_keys_are_facts_too():
    """«за_14_днів_грн» — 14 днів теж факт від коду: агент може його назвати, guard не має відкидати."""
    from budget_bot.agent.tools import _numbers
    out: set[float] = set()
    _numbers({"за_14_днів_грн": 2186, "звично_грн": 372}, out)
    assert {14.0, 2186.0, 372.0} <= out


def test_numbers_in_bucket_labels_are_facts():
    """Підписи груп breakdown («17–22», «100–300 грн») — дані інструмента; агент може сказати «з 17 до 22»."""
    from budget_bot.agent.tools import _numbers
    out: set[float] = set()
    _numbers({"групи": [{"група": "17–22", "грн": 3314}, {"група": "100–300 грн", "грн": 990}]}, out)
    assert {17.0, 22.0, 100.0, 300.0, 3314.0, 990.0} <= out
