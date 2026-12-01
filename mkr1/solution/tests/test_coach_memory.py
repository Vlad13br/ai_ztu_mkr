from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo


from budget_bot.domain.analytics import TxRow
from budget_bot.domain.goals import Goal, evaluate_goals, propose_goals
from budget_bot.domain.review import build_weekly, weekly_facts

KYIV = ZoneInfo("Europe/Kyiv")


def r(day, amount, desc="Ашан", category="Продукти", hour=12, intent=None, mcc=5411):
    return TxRow(time=int(datetime(2026, 10, day, hour, tzinfo=KYIV).timestamp()), amount=amount,
                 category=category, description=desc, cashback=0, intent=intent, mcc=mcc)


WEEK = ([r(d, -15_000, "Uklon", "Таксі й транспорт", mcc=4121) for d in (12, 13, 14, 15, 16, 17)]
        + [r(17, -200_000), r(18, -150_000), r(16, -90_000, "Glovo", "Доставка їжі", 23, "impulse"),
           r(17, -40_000, "Glovo", "Доставка їжі", 22, "impulse"), r(14, -30_000, "Viktoriia S.", "Кафе й ресторани",
                                                                     mcc=4829)])


def test_weekly_facts_have_merchants_weekdays_and_impulse_shops():
    rev = build_weekly(WEEK, [], WEEK, {"Продукти": 950_000}, 0.4, tz=KYIV)
    facts = weekly_facts(rev, days_left=20)
    shops = [m["магазин"] for m in facts["топ_магазинів"]]
    assert shops[0] == "Ашан" and "Viktoriia S." not in shops and len(shops) <= 5
    assert set(facts["по_днях_тижня_грн"]) == {"пн", "вт", "ср", "чт", "пт", "сб", "нд"}
    assert facts["найдорожчий_день"]["день"] == "сб"
    assert facts["імпульсні_магазини"] == [{"магазин": "Glovo", "покупок": 2, "грн": 1300}]
    assert "Viktoriia" not in str(facts)


def test_propose_goals_from_leak_and_ahead_category():
    rev = build_weekly(WEEK, [], WEEK, {"Продукти": 950_000}, 0.2, tz=KYIV)
    goals = propose_goals(rev, days_left=21)
    assert goals[0] == Goal("shop_visits", "Uklon", 3, 6)
    assert goals[1].kind == "category_week" and goals[1].name == "Продукти"
    assert goals[1].target == (950_000 - 350_000) * 7 // 21


def test_evaluate_goals():
    goals = [Goal("shop_visits", "Uklon", 3, 6), Goal("category_week", "Продукти", 200_000, 350_000)]
    week = [r(20, -15_000, "Uklon", "Таксі й транспорт")] * 2 + [r(21, -250_000)]
    results = evaluate_goals(goals, week)
    assert [(x.goal.name, x.actual, x.done) for x in results] == [("Uklon", 2, True), ("Продукти", 250_000, False)]


def test_format_weekly_shows_past_results_and_new_goals():
    from budget_bot.bot.texts import format_weekly
    from budget_bot.domain.goals import GoalResult
    rev = build_weekly(WEEK, [], WEEK, {"Продукти": 950_000}, 0.4, tz=KYIV)
    past = [GoalResult(Goal("shop_visits", "Uklon", 4, 9), 7, False),
            GoalResult(Goal("category_week", "Продукти", 146_200, 300_000), 120_000, True)]
    text = format_weekly(rev, past=past, goals=[Goal("shop_visits", "Uklon", 3, 6)])
    assert "Uklon" in text and "вийшло 7" in text and "❌" in text and "✅" in text
    assert "не більше 3" in text


async def test_weekly_text_saves_goals_and_closes_them_next_week(session_factory, monkeypatch):
    from budget_bot.bot import control
    from budget_bot.db import repo
    from budget_bot.db.models import Transaction
    from tests.factories import client_info
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.payday = 5
        await repo.upsert_accounts(s, 1, client_info())
        for i, d in enumerate((12, 13, 14, 15, 16, 17)):
            s.add(Transaction(id=f"u{i}", account_id="acc_black", time=int(datetime(2026, 10, d, 12, tzinfo=KYIV).timestamp()),
                              amount=-15_000, operation_amount=-15_000, currency_code=980, balance=0, mcc=4121,
                              original_mcc=4121, hold=False, cashback=0, commission=0, description="Uklon",
                              category="Таксі й транспорт", excluded=False))
        await s.commit()

    class Rates:
        async def get(self):
            return 40.0

    class NoAI:
        enabled = False
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=NoAI(), rates=Rates())
    monkeypatch.setattr(control, "_now", lambda c: datetime(2026, 10, 18, 20, tzinfo=KYIV))
    first = await control.weekly_text(ctx, 1)
    again = await control.weekly_text(ctx, 1)          # повторний /week того ж тижня — ті самі цілі
    assert "не більше 3" in first and "не більше 3" in again
    async with session_factory() as s:
        assert len(await repo.open_goals(s, 1)) == 1
    monkeypatch.setattr(control, "_now", lambda c: datetime(2026, 10, 25, 20, tzinfo=KYIV))
    nxt = await control.weekly_text(ctx, 1)
    assert "Минулого тижня" in nxt and "вийшло 0" in nxt and "✅" in nxt


def test_category_goal_picks_biggest_absolute_overshoot_and_frames_tiny_targets():
    from budget_bot.domain.goals import goal_text
    from budget_bot.domain.review import LimitStatus, WeeklyReview
    rev = WeeklyReview(spent=0, prev_spent=0, period_progress=0.19, answered=0, impulses=0, impulse_amount=0,
                       leak=None, top_categories=[("Продукти", 300_000), ("Доставка їжі", 89_100)],
                       limits=[LimitStatus("Доставка їжі", 89_100, 100_000, 0.89),
                               LimitStatus("Продукти", 406_900, 950_000, 0.43)])
    [goal] = propose_goals(rev, days_left=26)
    assert goal.name == "Продукти" and goal.target == (950_000 - 406_900) * 7 // 26
    tiny = Goal("category_week", "Доставка їжі", 2_900, 89_100)
    assert "без" in goal_text(tiny) and "29 грн" not in goal_text(tiny)


def test_weekly_prompt_forbids_inventing_past_goals():
    from budget_bot.coach import PURPOSES
    assert "Якщо «минулі_цілі» немає" in PURPOSES["weekly"]
