from budget_bot.bot.texts import format_price_range, format_verdict
from budget_bot.domain.habits import HabitForecast
from budget_bot.domain.verdict import NO, SAVINGS, YES, YES_BUT, price_range, purchase_verdict
from tests.test_control_texts import snap as base_snap


def habit(overshoot, projected=2_000_000):
    return HabitForecast(100_000, 110_000, projected, overshoot, (), True)


def snap(**over):
    data = dict(free_pool=1_000_000, spent_today=0, days_left=10, per_day=100_000, left_today=100_000, saved=0,
                savings_left=500_000, savings_monthly=500_000, habit=habit(-500_000), jars_total=0)
    data.update(over)
    return base_snap(**data)


def test_yes_and_boundary():
    v = purchase_verdict(snap(), 300_000)
    assert v.level == YES and v.free_after == 700_000 and v.per_day_after == 70_000
    assert purchase_verdict(snap(habit=habit(-1_000_000)), 500_000).level == YES   # лишається рівно «відкласти»


def test_yes_but_when_habit_overshoots():
    v = purchase_verdict(snap(habit=habit(-200_000)), 300_000)
    assert v.level == YES_BUT and v.overshoot_after == 100_000


def test_habit_overshoot_beats_savings_warning():
    # вистачає, але й мету не виконаєш, і у звичному темпі до зарплати не вистачить — головне друге
    v = purchase_verdict(snap(habit=habit(-100_000)), 800_000)
    assert v.level == YES_BUT and v.from_savings == 300_000


def test_savings_when_goal_cannot_be_met():
    v = purchase_verdict(snap(habit=habit(-1_000_000)), 800_000)
    assert v.level == SAVINGS and v.from_savings == 300_000
    assert (v.savings_pct_now, v.savings_pct_after) == (100, 40)


def test_no_when_money_runs_out():
    v = purchase_verdict(snap(), 1_100_000)
    assert v.level == NO and v.from_savings == 500_000


def test_existing_deficit_is_no():
    v = purchase_verdict(snap(free_pool=-200_000), 100_000)
    assert v.level == NO and v.free_now == -200_000 and v.from_savings == 0


def test_without_habit_and_without_savings_plan():
    v = purchase_verdict(snap(habit=None, savings_monthly=0, savings_left=0), 300_000)
    assert v.level == YES and v.overshoot_after is None and v.savings_pct_after is None


def test_format_verdict():
    text = format_verdict(purchase_verdict(snap(jars_total=1_200_000, savings_left=0, savings_monthly=0), 600_000))
    assert "Покупка за 6 000 грн" in text and "🟡 можна, але" in text
    assert "1 000 грн → 400 грн/день (10 дн.)" in text and "лишиться вільних: 4 000 грн" in text
    assert "перевищиш на ~1 000 грн (без покупки вкладаєшся)" in text
    assert "У банках: 12 000 грн" in text and "після зарплати (~6 листопада)" in text
    text = format_verdict(purchase_verdict(snap(habit=habit(-1_000_000)), 800_000))
    assert "на 40% замість 100%" in text and "щоб відкласти за планом" in text and "/plan" not in text
    assert "Вільних до зарплати лише: 10 000 грн" in format_verdict(purchase_verdict(snap(), 1_100_000))


def test_small_purchase_within_today_is_yes_even_over_pace():
    over = snap(habit=habit(300_000), left_today=100_000)
    small = purchase_verdict(over, 100_000)
    assert small.level == YES and small.fits_today
    assert "Вкладається в сьогоднішній бюджет" in format_verdict(small)
    assert "перевищиш" in format_verdict(small)          # чесно показуємо темп, але вердикт — «можна»
    assert purchase_verdict(over, 100_100).level == YES_BUT


def test_small_purchase_today_ignores_savings_goal():
    v = purchase_verdict(snap(free_pool=550_000, habit=None), 100_000)
    assert v.level == YES and v.fits_today and v.from_savings == 50_000


def test_price_range_comfort_max_and_steps():
    # вільно 10 000, відкласти 2 000; звично на щодень 5 000 → комфорт 3 000, максимум 10 000 − 80% × 5 000
    s = snap(savings_left=200_000, habit=HabitForecast(70_000, 50_000, 500_000, -200_000, (), True))
    p = price_range(s)
    assert p.comfort == 300_000 and p.maximum == 600_000
    assert p.steps == ((300_000, 70_000), (450_000, 55_000), (600_000, 40_000)) and p.per_day_at_max == 40_000


def test_price_range_never_above_free_money_and_zero_when_broke():
    p = price_range(snap(free_pool=200_000, habit=None))
    assert p.comfort == 0 and p.maximum == 200_000
    broke = price_range(snap(free_pool=-100_000))
    assert broke.maximum == 0 and "вільних грошей на покупку немає" in format_price_range(broke)


def test_format_price_range_text():
    text = format_price_range(price_range(snap(savings_left=200_000,
                                               habit=HabitForecast(70_000, 50_000, 500_000, -200_000, (), True))))
    assert "Комфортно: до <b>3 000 грн</b>" in text and "Максимум: <b>6 000 грн</b>" in text
    assert "4 500 грн → 550 грн/день" in text and "запас на великі" not in text


def test_price_range_warns_when_daily_short():
    p = price_range(snap(savings_left=200_000, habit=HabitForecast(70_000, 50_000, 500_000, 150_000, (), True)))
    assert p.comfort == 300_000 and p.daily_short == 150_000
    assert "бракує ~1 500 грн" in format_price_range(p)
