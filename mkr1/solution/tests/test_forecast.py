from datetime import date

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.forecast import (
    available_funds, daily_spent, days_left, forecast, on_day,
    pay_period, saved_amount, variable_spent,
)

SALARIES = [date(2026, 8, 7), date(2026, 9, 3), date(2026, 10, 6)]


def test_on_day_clamps_to_month_end():
    assert on_day(2026, 2, 31) == date(2026, 2, 28)


def test_period_starts_at_last_salary_and_ends_on_typical_day():
    p = pay_period(date(2026, 10, 11), SALARIES, fallback_day=1)
    assert p.start == date(2026, 10, 6)
    # інтервал (27, 33) → 30 днів дав би 5.11; «той самий день» — 6.11; беремо пізнішу, обережнішу дату
    assert p.next_payday == date(2026, 11, 6)
    assert p.late is False


def test_salary_today_starts_new_period():
    p = pay_period(date(2026, 10, 6), SALARIES, fallback_day=1)
    assert p.start == date(2026, 10, 6) and p.next_payday == date(2026, 11, 6)


def test_early_salary_next_payday_is_next_month():
    p = pay_period(date(2026, 10, 31), [date(2026, 9, 5), date(2026, 10, 30)], fallback_day=1)
    assert p.start == date(2026, 10, 30)
    # інтервал обрізається до 28–31 дня → 30.10 + 31
    assert p.next_payday == date(2026, 11, 30)
    assert (p.next_payday - p.start).days > 15


def test_late_salary_payday_is_tomorrow():
    p = pay_period(date(2026, 11, 9), SALARIES, fallback_day=1)
    assert p.start == date(2026, 10, 6)
    assert p.next_payday == date(2026, 11, 12) and p.late is True   # буфер 3 дні, а не «все на сьогодні»


def test_no_salary_history_uses_fallback_day():
    p = pay_period(date(2026, 10, 11), [], fallback_day=5)
    assert p.start == date(2026, 10, 5) and p.next_payday == date(2026, 11, 5)
    p = pay_period(date(2026, 10, 3), [], fallback_day=5)
    assert p.start == date(2026, 9, 5) and p.next_payday == date(2026, 10, 5)


def test_days_left_at_least_one():
    assert days_left(date(2026, 10, 11), date(2026, 11, 6)) == 26
    assert days_left(date(2026, 11, 6), date(2026, 11, 6)) == 1


def test_available_funds_converts_usd_and_subtracts_credit_limit():
    cards = [(117_602, 0, 980), (1_500_000, 1_000_000, 980), (78_093, 0, 840)]
    total, missing = available_funds(cards, usd_rate=41.5)
    assert total == 117_602 + 500_000 + round(78_093 * 41.5)
    assert missing is False


def test_available_funds_without_rate_skips_usd():
    total, missing = available_funds([(100_000, 0, 980), (5_000, 0, 840)], usd_rate=None)
    assert total == 100_000 and missing is True


def test_available_funds_credit_card_in_debt_is_negative():
    assert available_funds([(800_000, 1_000_000, 980)], None) == (-200_000, False)


def test_forecast_warns_when_pace_runs_out():
    # 6 днів періоду, витрачено 6 000 дискреційних → 1 000/день; вільних 10 000, лишилось 26 днів
    f = forecast(date(2026, 10, 11), date(2026, 10, 6), date(2026, 11, 6),
                 available=1_200_000, spent_period=600_000, upcoming=200_000, savings_left=0)
    assert f.pace == 100_000
    assert f.projected_left == 1_000_000 - 100_000 * 26
    assert f.run_out == date(2026, 10, 21)


def test_forecast_ok_has_no_run_out():
    f = forecast(date(2026, 10, 11), date(2026, 10, 6), date(2026, 11, 6),
                 available=5_000_000, spent_period=60_000, upcoming=0, savings_left=0)
    assert f.projected_left > 0 and f.run_out is None


def test_forecast_already_negative_runs_out_today():
    f = forecast(date(2026, 10, 11), date(2026, 10, 6), date(2026, 11, 6),
                 available=100_000, spent_period=0, upcoming=500_000, savings_left=0)
    assert f.run_out == date(2026, 10, 11)


def row(amount, category):
    return TxRow(time=0, amount=amount, category=category, description="X", cashback=0)


def test_daily_spent_counts_groceries_but_not_big_excluded_or_refunds():
    rows = [row(-10_000, "Кафе й ресторани"), row(2_000, "Кафе й ресторани"),
            row(-50_000, "Продукти"), row(-99_000, "Між своїми рахунками"), row(-5_000, "Розваги"),
            row(-400_000, "Одяг і взуття"), row(-150_000, "Перекази людям"), row(-30_000, "Перекази людям")]
    # повернення — у балансі, а не «на сьогодні»; взуття й великий переказ — із запасу на великі
    assert daily_spent(rows) == 10_000 + 50_000 + 5_000 + 30_000


def test_daily_spent_skips_fixed_payments():
    rows = [row(-10_000, "Кафе й ресторани"),
            TxRow(time=0, amount=-50_000, category="Підписки", description="Netflix", cashback=0)]
    assert daily_spent(rows, {"Netflix"}) == 10_000


def test_daily_spent_skips_purchase_cancelled_same_day():
    buy = TxRow(time=0, amount=-4_524, category="Підписки", description="DigitalOcean", cashback=0)
    cancel = TxRow(time=1, amount=4_524, category="Підписки", description="Скасування. DigitalOcean", cashback=0)
    other = row(-10_000, "Кафе й ресторани")
    assert daily_spent([buy, cancel, other]) == 10_000
    assert daily_spent([buy, buy, cancel]) == 4_524          # скасовано лише одну з двох
    partial = TxRow(time=1, amount=2_000, category="Підписки", description="Скасування. DigitalOcean", cashback=0)
    assert daily_spent([buy, partial]) == 4_524              # часткове — звичайне повернення


def test_saved_amount_counts_jar_topups():
    assert saved_amount([row(-100_000, "Відкладено"), row(-1_000, "Продукти")]) == 100_000


def test_payday_morning_before_salary_is_not_whole_pool_today():
    p = pay_period(date(2026, 11, 6), SALARIES, fallback_day=1)
    assert p.late is False and days_left(date(2026, 11, 6), p.next_payday) == 3   # буфер 3 дні, але без «запізнюється»


def test_salaries_around_month_boundary():
    dates = [date(2026, 5, 30), date(2026, 7, 1), date(2026, 7, 31), date(2026, 9, 2),
             date(2026, 9, 30), date(2026, 10, 1)]
    p = pay_period(date(2026, 10, 1), dates, fallback_day=1)
    assert p.start == date(2026, 9, 30) and p.next_payday == date(2026, 10, 31)


def test_second_income_soon_after_salary_does_not_restart_period():
    p = pay_period(date(2026, 10, 20), [date(2026, 9, 5), date(2026, 10, 5), date(2026, 10, 15)], 1)
    assert p.start == date(2026, 10, 5)


def test_fallback_day_31_in_short_month():
    p = pay_period(date(2026, 9, 30), [], fallback_day=31)
    assert p.start == date(2026, 9, 30) and p.late is False


def test_variable_spent_counts_mandatory_but_not_fixed_payments():
    rows = [row(-10_000, "Кафе й ресторани"), row(-50_000, "Продукти"),
            TxRow(time=0, amount=-772_000, category="Розстрочка", description="Андрій", cashback=0),
            row(-99_000, "Між своїми рахунками")]
    assert variable_spent(rows, {"Андрій"}) == 60_000


def test_zero_usd_balance_without_rate_is_not_missing():
    assert available_funds([(100_000, 0, 980), (0, 0, 840)], usd_rate=None) == (100_000, False)


def test_budget_spent_skips_taxes_and_excluded():
    from budget_bot.domain.forecast import budget_spent
    rows = [row(-10_000, "Кафе й ресторани"), row(2_000, "Кафе й ресторани"),
            row(-190_200, "Податки"), row(-50_000, "Відкладено"), row(-30_000, "Продукти")]
    assert budget_spent(rows) == 38_000


def test_planned_purchase_skipped_in_daily_and_pace():
    rows = [TxRow(1, -300_000, "Одяг і взуття", "Intertop", 0, planned=True),
            TxRow(2, -10_000, "Кафе й ресторани", "Кава", 0)]
    assert daily_spent(rows) == 10_000
    assert variable_spent(rows, set()) == 10_000



def test_monthly_salary_on_same_day_not_predicted_early():
    days = [date(2026, m, 6) for m in range(9, 13)] + [date(2027, m, 6) for m in (1, 2, 3)]
    p = pay_period(date(2027, 4, 5), days, 5)
    assert p.next_payday == date(2027, 4, 6) and not p.late
    p2 = pay_period(date(2026, 11, 4), [date(2026, 9, 6), date(2026, 10, 6)], 5)
    assert p2.next_payday == date(2026, 11, 6)


def test_jar_withdrawal_reduces_saved():
    rows = [TxRow(0, -150_000, "Відкладено", "На банку «Резерв»", 0),
            TxRow(1, 100_000, "Між своїми рахунками", "З банки «Резерв»", 0)]
    assert saved_amount(rows) == 50_000
    assert saved_amount(rows[1:]) == 0


def test_early_salary_does_not_pull_next_payday_earlier():
    from datetime import date
    from budget_bot.domain.forecast import pay_period
    paydays = [date(2026, 7, 25), date(2026, 8, 25), date(2026, 9, 25), date(2026, 10, 23)]   # 23.10 — пʼятниця
    p = pay_period(date(2026, 10, 24), paydays, 25)
    assert p.start == date(2026, 10, 23) and p.next_payday == date(2026, 11, 25)


def test_payday_morning_is_not_late_yet():
    from datetime import date
    from budget_bot.domain.forecast import pay_period
    paydays = [date(2026, 8, 6), date(2026, 9, 6), date(2026, 10, 6)]
    assert pay_period(date(2026, 11, 6), paydays, 6).late is False
    assert pay_period(date(2026, 11, 7), paydays, 6).late is True
