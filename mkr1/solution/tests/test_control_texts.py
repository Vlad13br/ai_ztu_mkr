from datetime import date

import pytest

from budget_bot.bot.parsing import parse_amount
from budget_bot.bot.texts import format_overview, format_salary_notice, format_today
from budget_bot.budget import BudgetSnapshot
from budget_bot.domain.forecast import Forecast, PayPeriod
from budget_bot.domain.habits import HabitForecast


def snap(**over):
    data = dict(today=date(2026, 10, 11),
                period=PayPeriod(date(2026, 10, 6), date(2026, 11, 6), late=False),
                days_left=26, available=4_070_000, usd_missing=False, upcoming=772_000,
                savings_monthly=500_000, saved=0, savings_left=500_000, per_day=107_600,
                left_today=97_600, spent_period=70_000,
                forecast=Forecast(pace=11_666, projected_left=2_500_000, run_out=None))
    data.update(over)
    return BudgetSnapshot(**data)


@pytest.mark.parametrize("arg,expected", [("3000", 300_000), ("3 000", 300_000), ("2500,50", 250_050),
                                          ("0", 0)])
def test_parse_amount(arg, expected):
    assert parse_amount(arg) == expected


@pytest.mark.parametrize("arg", [None, "", "-5", "abc", "1.2.3"])
def test_parse_amount_rejects(arg):
    with pytest.raises(ValueError):
        parse_amount(arg)


def test_format_today_is_one_number():
    text = format_today(snap())
    assert text == "☀️ <b>На щоденні покупки сьогодні: 976 грн</b>"
    spent = format_today(snap(spent_today=100_000))
    assert "(вже витратив 1 000 грн)" in spent


def test_format_today_warns_when_mandatory_not_covered():
    # сьогодні вже витратив 600: free_pool ще додатний, але на обовʼязкові бракує 2 000
    assert "бракує 2 000 грн на обовʼязкове" in format_today(snap(available=500_000, upcoming=700_000,
                                                                  free_pool=400_000, spent_today=600_000))


def test_format_today_warns_missing_usd_and_late_salary():
    text = format_today(snap(usd_missing=True, period=PayPeriod(date(2026, 10, 6), date(2026, 11, 10), late=True)))
    assert "курс" in text.lower()
    assert "Зарплати ще немає" in text


def test_format_salary_notice_warns_missing_usd():
    assert "курс" in format_salary_notice(snap(usd_missing=True)).lower()


def test_format_salary_notice():
    text = format_salary_notice(snap())
    assert "Зарплата" in text and "1 076 грн" in text


from budget_bot.bot.parsing import parse_limit_args
from budget_bot.bot.texts import format_limit_alert, format_limits


@pytest.mark.parametrize("arg,expected", [
    ("кафе 3000", ("Кафе й ресторани", 300_000)),
    ("Одяг 2 000", ("Одяг і взуття", 200_000)),
    ("розваги 0", ("Розваги", 0)),
])
def test_parse_limit_args(arg, expected):
    assert parse_limit_args(arg) == expected


@pytest.mark.parametrize("arg", [None, "", "кафе", "3000", "немає 100", "відкладено 100", "п 100"])
def test_parse_limit_args_rejects(arg):
    with pytest.raises(ValueError):
        parse_limit_args(arg)


def test_format_limit_alert_mentions_day_of_period():
    text = format_limit_alert("Кафе й ресторани", 80, 240_000, 300_000, day_no=12, period_days=31)
    assert "80%" in text and "2 400 грн" in text and "3 000 грн" in text and "12-й день з 31" in text


def test_format_limit_alert_over_limit():
    assert "перевищено" in format_limit_alert("Розваги", 100, 330_000, 300_000, 20, 31).lower()


def test_format_limits_table():
    text = format_limits([("Кафе й ресторани", 120_000, 300_000, True), ("Продукти", 500_000, 1_000_000, False)],
                         [("Подарунки", 492_500, 0), ("Дім", 307_200, 80_000), ("Спорт", 99_900, None)])
    assert "1 200 грн з 3 000 грн (40%) ✍️" in text and "5 000 грн з 10 000 грн (50%)\n" in text
    assert "Подарунки: 4 925 грн · зазвичай майже не буває" in text and "Дім: 3 072 грн · зазвичай ~800 грн" in text
    assert "історії ще немає" in text and "/limit кафе авто" in text
    assert "зʼявляться" in format_limits([], [])


from types import SimpleNamespace

from budget_bot.bot.keyboards import recurring_keyboard
from budget_bot.bot.texts import format_recurring


def payment(id_, desc, confirmed):
    return SimpleNamespace(id=id_, description=desc, category="Розстрочка", amount=772_000, day=17,
                           confirmed=confirmed)


def test_recurring_keyboard_confirm_undecided_and_remove_confirmed():
    kb = recurring_keyboard([payment(1, "Андрій", None), payment(2, "Netflix", True),
                             payment(3, "Old", False)])
    data = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert data == ["rec:1:1", "rec:1:0", "rec:1:u", "rec:2:0", "rec:2:u", "instq:2"]  # ⏳ — розстрочка без терміну


def test_format_recurring_groups():
    text = format_recurring([payment(1, "Андрій", True), payment(2, "<b>X</b>", None), payment(3, "Y", False)])
    assert "Андрій" in text and "7 720 грн" in text and "17-го" in text
    assert "&lt;b&gt;" in text
    assert "Y" not in text


def test_format_recurring_empty():
    assert "не знайшов" in format_recurring([]).lower()


def test_format_recurring_totals_unneeded_and_new():
    sub = payment(4, "Netflix", None)
    sub.amount, sub.unneeded = 24_000, True
    text = format_recurring([payment(1, "Андрій", True), payment(2, "Y", False), sub], new_ids={4})
    assert "Регулярні списання: 2</b> · ~7 960 грн/міс" in text
    assert "Непотрібні: 1 — можлива економія ~240 грн/міс" in text and "нічого не скасовує" in text
    assert "🆕" in text and "Netflix" in text
    kb = recurring_keyboard([sub])
    assert [b.callback_data for row in kb.inline_keyboard for b in row] == ["rec:4:u"]


@pytest.mark.parametrize("arg", ["здоров'я 1000", "здоров’я 1000"])
def test_parse_limit_args_accepts_any_apostrophe(arg):
    assert parse_limit_args(arg) == ("Здоровʼя", 100_000)


def test_parse_salary_arg():
    from budget_bot.bot.parsing import parse_salary_pattern
    assert parse_salary_pattern("Acme") == "acme"
    assert parse_salary_pattern("-") == ""          # очистити
    with pytest.raises(ValueError):
        parse_salary_pattern("ab")
    with pytest.raises(ValueError):
        parse_salary_pattern("")


def test_settings_text_escapes_salary_pattern():
    from types import SimpleNamespace
    from budget_bot.bot.texts import format_settings
    user = SimpleNamespace(mono_token_enc="x", payday=5, quiet_from=23, quiet_to=8,
                           savings_monthly=0, savings_usd=0, salary_pattern="<b>")
    assert "&lt;b&gt;" in format_settings(user)


def test_format_today_asks_for_income():
    assert "/income" in format_today(snap(needs_income=True))


def test_salary_notice_asks_for_income():
    assert "/income" in format_salary_notice(snap(needs_income=True))


def test_info_mentions_every_command_and_button():
    from budget_bot.bot.keyboards import INFO_BUTTON, main_keyboard
    from budget_bot.bot.texts import format_info
    text = format_info()
    for cmd in ("/today", "/income", "/limit", "/recurring", "/save", "/report", "/salary",
                "/payday", "/quiet", "/connect", "/settings"):
        assert cmd in text, cmd
    assert len(text) < 4096
    kb = main_keyboard()
    assert INFO_BUTTON in [b.text for row in kb.keyboard for b in row]


@pytest.mark.parametrize("arg,expected", [("100$", ("usd", 10_000)), ("$100", ("usd", 10_000)),
                                          ("5000", ("uah", 500_000)), ("0", ("uah", 0))])
def test_parse_savings(arg, expected):
    from budget_bot.bot.parsing import parse_savings
    assert parse_savings(arg) == expected


def test_settings_shows_usd_savings():
    from types import SimpleNamespace
    from budget_bot.bot.texts import format_settings
    user = SimpleNamespace(mono_token_enc="x", payday=5, quiet_from=23, quiet_to=8,
                           savings_monthly=0, savings_usd=10_000, salary_pattern=None)
    assert "$100" in format_settings(user)


def test_intent_keyboard_and_question_text():
    from budget_bot.bot.keyboards import intent_keyboard
    from budget_bot.bot.texts import format_intent_question
    from budget_bot.domain.suspicion import Signal
    data = [b.callback_data for row in intent_keyboard("ZuHWzqkKGVo=ZuHWzqkKGVo=").inline_keyboard for b in row]
    assert data == ["intent:ZuHWzqkKGVo=ZuHWzqkKGVo=:p", "intent:ZuHWzqkKGVo=ZuHWzqkKGVo=:i",
                    "intent:ZuHWzqkKGVo=ZuHWzqkKGVo=:n"]
    assert all(len(d.encode()) <= 64 for d in data)
    text = format_intent_question([Signal("big", "У «<b>» зазвичай ~500 грн, а тут 1 450 грн"),
                                   Signal("night", "Покупка о 23:40")])
    assert "&lt;b&gt;" in text and "23:40" in text and "заплановано" in text


def test_format_weekly():
    from budget_bot.bot.texts import format_weekly, weekly_fallback_tip
    from budget_bot.domain.review import Leak, LimitStatus, WeeklyReview
    rev = WeeklyReview(spent=850_000, prev_spent=1_000_000,
                       limits=[LimitStatus("Продукти", 600_000, 950_000, 0.63)], period_progress=0.45,
                       answered=4, impulses=2, impulse_amount=90_000,
                       leak=Leak("shop", "Гурман", 190_000, 14), top_categories=[("Продукти", 400_000)])
    text = format_weekly(rev)
    assert "8 500 грн" in text and "15%" in text           # менше на 15%
    assert "63%" in text and "45%" in text
    assert "2 з 4" in text and "900 грн" in text
    assert "Гурман" in text and "14" in text
    assert "Гурман" in weekly_fallback_tip(rev)


@pytest.mark.parametrize("text,expected", [
    ("чи можу я купити навушники за 3000?", 300_000), ("кросівки 3 000 грн", 300_000),
    ("ps5 за 25к", 2_500_000), ("2.5k на подарунок", 250_000), ("чи нормально я живу?", None),
])
def test_parse_question_amount(text, expected):
    from budget_bot.bot.parsing import parse_question_amount
    assert parse_question_amount(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("скільки я витратив на таксі за 30 днів?", None), ("топ-3 категорії за 90 днів", None),
    ("що змінилось за 2 тижні", None), ("за 3 місяці", None), ("витрати за 1 рік", None),
    ("на 20% менше", None), ("чи можу купити навушники за 3000 за 30 днів до зарплати?", 300_000),
])
def test_parse_question_amount_ignores_periods(text, expected):
    """«за 30 днів» — період, не ціна: інакше /ask показує вердикт про покупку за 30 грн."""
    from budget_bot.bot.parsing import parse_question_amount
    assert parse_question_amount(text) == expected





def test_no_tips_text():
    from budget_bot.bot.texts import NO_TIPS
    assert "не бачу" in NO_TIPS.lower()


def test_format_ai_log():
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from budget_bot.bot.texts import format_ai_log
    logs = [SimpleNamespace(created_at=1_791_740_000, purpose="ask", ok=True, tokens_in=120, tokens_out=40,
                            cost_micro_usd=42, request='{"сума_грн": 3000, "x": "<b>"}', response="Так")]
    text = format_ai_log(logs, count=7, cost_micro=1_234, tz=ZoneInfo("Europe/Kyiv"))
    assert "7" in text and "$0.0012" in text and "120" in text and "&lt;b&gt;" in text


def test_info_mentions_coach_commands():
    from budget_bot.bot.texts import format_info
    for cmd in ("/ask", "/tips", "/week", "/ai"):
        assert cmd in format_info()


@pytest.mark.parametrize("text,expected", [("iphone 15 за 40000", 4_000_000), ("2 речі по 500 грн", 50_000),
                                           ("куплю 3 футболки по 400", 40_000)])
def test_parse_question_amount_picks_price(text, expected):
    from budget_bot.bot.parsing import parse_question_amount
    assert parse_question_amount(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("шо значить шо на картах сума більша ніж зп ? 💳 На картках і в банках: 12 345 грн "
     "💵 Із зарплати лишилось: 9 876 грн", None),
    ("чому в мене лишилось 5000 грн?", None), ("звідки 1200 грн на рахунку?", None),
    ("чому не можу купити навушники за 3000?", 300_000),     # намір купити важливіший
])
def test_explain_question_has_no_price(text, expected):
    """Пояснення з сумою з повідомлення бота — не вердикт «Покупка за 12 345 грн»."""
    from budget_bot.bot.parsing import parse_question_amount
    assert parse_question_amount(text) == expected


def test_intent_question_names_the_purchase():
    from budget_bot.bot.texts import format_intent_question
    from budget_bot.domain.suspicion import Signal
    text = format_intent_question([Signal("night", "Покупка о 23:40")], "Glovo", -45_000)
    assert "Glovo" in text and "450 грн" in text


def test_ai_log_unknown_price():
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from budget_bot.bot.texts import format_ai_log
    logs = [SimpleNamespace(created_at=1, purpose="ask", ok=True, tokens_in=1, tokens_out=1, cost_micro_usd=0,
                            request="{}", response="[claude-sonnet-4-6] ok")]
    assert "ціна невідома" in format_ai_log(logs, 1, 0, ZoneInfo("Europe/Kyiv"))


def habit(**over):
    data = dict(safe_per_day=69_000, habit_per_day=78_000, projected=2_028_000, overshoot=170_000,
                risky=("Кафе й ресторани", "Таксі й транспорт"), from_history=True)
    data.update(over)
    return HabitForecast(**data)


def test_format_today_has_no_habit_or_savings_noise():
    text = format_today(snap(habit=habit(), savings_usd=10_000, income_usd=105_000, income_uah=4_693_500))
    assert "темп" not in text and "відкласти" not in text and "$" not in text and "\n" not in text


def test_format_overview_income_mode():
    text = format_overview(snap(cards_total=1_740_000, jars_total=200_000, income_usd=105_000,
                                income_uah=4_693_500, available=4_070_000, free_pool=2_798_000,
                                spent_today=0, habit=habit()))
    assert "На картках" not in text and "19 400 грн" not in text   # гроші понад зарплату (податки) не показуються
    assert "У банках (відкладено): 2 000 грн" in text
    assert "Із зарплати лишилось" in text and "40 700 грн" in text
    assert "−7 720 грн" in text and "32 980 грн" in text      # після обовʼязкових
    assert "На щоденні покупки: <b>1 076 грн/день</b>" in text
    assert "Мета відкласти 5 000 грн: відкладено 0 грн, ще 5 000 грн — якщо вийде" in text
    assert "Безпечний ліміт на щодень: 690 грн/день" in text
    assert "звичний темп на щодень: 780 грн/день" in text
    assert "1 700 грн" in text and "кафе й ресторани та таксі й транспорт" in text


def test_format_overview_without_income_shows_cards():
    text = format_overview(snap(cards_total=1_740_000, jars_total=200_000, income_uah=None, available=1_740_000))
    assert "На картках і в банках: 19 400 грн" in text and "з них у банках" in text


def test_format_overview_minimal():
    text = format_overview(snap(cards_total=4_070_000, jars_total=0, upcoming=0, savings_left=0, savings_monthly=0,
                                available=4_070_000, free_pool=4_070_000, spent_today=0,
                                habit=habit(overshoot=-300_000, risky=())))
    assert "у банках" not in text and "Обовʼязкові" not in text and "відкласти" not in text
    assert "вкладешся" in text and "3 000 грн" in text and "ризик" not in text


def test_format_overview_little_history_note():
    text = format_overview(snap(habit=habit(from_history=False)))
    assert "історії ще мало" in text


def test_format_anomaly_texts():
    from budget_bot.bot.texts import format_anomaly
    from budget_bot.domain.anomalies import Anomaly
    cat = format_anomaly(Anomaly("category", "Таксі й транспорт", "Таксі й транспорт", 98_000, 61_000, 9, "Uklon"))
    assert "🚕 Таксі й транспорт" in cat and "980 грн, звично ~610 грн (+61%)" in cat
    assert "Переважно «Uklon»" in cat and f"~{37_000 * 30 // 14 // 100} грн" in cat.replace(" ", " ")
    shop = format_anomaly(Anomaly("shop", "Café <b>", "Кафе й ресторани", 100_000, 60_000, 10))
    assert "«Café &lt;b&gt;» (Кафе й ресторани)" in shop and "Переважно" not in shop


def test_format_analysis_shows_groups():
    from budget_bot.bot.texts import format_analysis
    text = format_analysis({"період": "06.09–05.10", "витрачено_грн": 30_000,
                            "групи_витрат": {"необхідне_грн": 18_000, "важливе_грн": 9_000, "зайве_грн": 0}})
    assert "🧱 Необхідне 18 000 грн · 💚 Важливе 9 000 грн" in text and "Зайве" not in text


def test_amount_limits():
    from budget_bot.bot.parsing import parse_amount
    with pytest.raises(ValueError):
        parse_amount("1 2 3")
    with pytest.raises(ValueError):
        parse_amount("999999999999999999999")
    assert parse_amount("40 000") == 4_000_000


@pytest.mark.parametrize("arg", ["0001-01", "1.0001", "9999-12"])
def test_month_arg_rejects_absurd_years(arg):
    from budget_bot.domain.analytics import parse_month_arg
    with pytest.raises(ValueError):
        parse_month_arg(arg, date(2026, 10, 12))


def test_format_today_yesterday_line():
    up = format_today(snap(yesterday_spent=0, limit_delta=3_900))
    assert "↗️ Вчора зекономив (витратив 0 грн) — тому сьогодні на 39 грн більше" in up
    down = format_today(snap(yesterday_spent=90_000, limit_delta=-4_000))
    assert "↘️ Вчора перевитратив (витратив 900 грн) — тому сьогодні на 40 грн менше" in down
    assert "Вчора" not in format_today(snap(yesterday_spent=50_000, limit_delta=500))   # < 10 грн — шум


def test_is_price_question():
    from budget_bot.bot.parsing import is_price_question
    assert is_price_question("хочу купить взуття на зиму за який ліміт можна шукать?")
    assert is_price_question("за скільки можна взяти куртку")
    assert not is_price_question("як зекономити на таксі?")
    assert not is_price_question("скільки я витратив на кафе")


def test_salary_breakdown_with_income_and_installments():
    from budget_bot.bot.texts import format_salary_breakdown
    s = snap(income_uah=4_805_200, available=4_805_200, upcoming=1_035_300, per_day=125_600, savings_left=0,
             upcoming_items=(("Андрій", 772_000), ("Платіж RozetkaPay", 263_300)))
    text = format_salary_breakdown(s)
    assert text.splitlines() == ["На руки: 48 052 грн", "− Андрій: 7 720 грн", "− Платіж RozetkaPay: 2 633 грн",
                                 "= на життя <b>37 699 грн</b> → ~1 256 грн/день"]


def test_salary_breakdown_after_spending_and_merged_dues():
    from budget_bot.bot.texts import format_salary_breakdown
    s = snap(income_uah=4_805_200, available=4_000_000, upcoming=200_000, savings_left=0,
             upcoming_items=(("X", 100_000), ("X", 100_000)))
    text = format_salary_breakdown(s)
    assert "− вже витрачено: 8 052 грн" in text and "− X: 2 000 грн" in text
    assert "= на життя <b>38 000 грн</b>" in text


def test_pace_alert_text():
    from budget_bot.bot.texts import format_pace_alert
    s = snap(today=date(2026, 10, 23), income_uah=4_805_200, mandatory_period=1_035_300, spent_period=2_884_700,
             available=1_920_500, upcoming=1_035_300, days_left=14, per_day=63_200,
             period=PayPeriod(date(2026, 10, 6), date(2026, 11, 4), late=False))
    text = format_pace_alert(75, s)
    assert "Пішло 77% грошей на життя" in text and "28 847 грн з 37 699 грн" in text
    assert "62% періоду (18-й день з 29)" in text
    assert "Лишилось 8 852 грн на 14 дн. — ~632 грн/день" in text


def _agent_log(request, purpose="agent_ask"):
    from types import SimpleNamespace
    return SimpleNamespace(created_at=1, purpose=purpose, ok=True, tokens_in=1, tokens_out=1,
                           cost_micro_usd=5, request=request, response="відповідь")


def test_ai_log_agent_shows_steps_and_tools():
    import json
    from zoneinfo import ZoneInfo
    from budget_bot.bot.texts import format_ai_log
    req = json.dumps({"input": "q", "steps": [{"tool": "top"}, {"tool": "breakdown"}]})
    text = format_ai_log([_agent_log(req)], 1, 5, ZoneInfo("Europe/Kyiv"))
    assert "кроків: 2 · інструменти: top, breakdown" in text


def test_ai_log_agent_malformed_json_tolerated():
    from zoneinfo import ZoneInfo
    from budget_bot.bot.texts import format_ai_log
    text = format_ai_log([_agent_log("{not json", "agent_tips")], 1, 5, ZoneInfo("Europe/Kyiv"))
    assert "agent_tips" in text and "кроків" not in text


def test_ai_log_agent_no_steps():
    import json
    from zoneinfo import ZoneInfo
    from budget_bot.bot.texts import format_ai_log
    req = json.dumps({"input": "q", "steps": []})
    assert "кроків: 0" in format_ai_log([_agent_log(req)], 1, 5, ZoneInfo("Europe/Kyiv"))
