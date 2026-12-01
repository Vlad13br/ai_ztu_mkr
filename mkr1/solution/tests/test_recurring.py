from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.recurring import RecurringCandidate, detect_recurring, upcoming_total

KYIV = ZoneInfo("Europe/Kyiv")
TODAY = date(2026, 10, 11)


def at(y, m, d, amount, desc, category="Розстрочка"):
    ts = int(datetime(y, m, d, 12, tzinfo=KYIV).timestamp())
    return TxRow(time=ts, amount=amount, category=category, description=desc, cashback=0)


def test_monthly_payment_with_stable_amount_detected():
    rows = [at(2026, 8, 20, -772_000, "Андрій"), at(2026, 9, 15, -772_000, "Андрій")]
    assert detect_recurring(rows, TODAY, KYIV) == [
        RecurringCandidate("Андрій", "Розстрочка", 772_000, 17)]


def test_frequent_shop_is_not_recurring():
    rows = [at(2026, m, d, -50_000, "Ашан", "Продукти") for m in (7, 8, 9) for d in (3, 17)]
    assert detect_recurring(rows, TODAY, KYIV) == []


def test_unstable_amount_is_not_recurring():
    rows = [at(2026, 8, 24, -75_000, "545708****9074", "Комуналка й звʼязок"),
            at(2026, 9, 14, -132_000, "545708****9074", "Комуналка й звʼязок")]
    assert detect_recurring(rows, TODAY, KYIV) == []


def test_single_month_and_excluded_are_ignored():
    rows = [at(2026, 9, 1, -10_000, "Netflix", "Підписки"),
            at(2026, 8, 5, -500_000, "На чорну картку", "Між своїми рахунками"),
            at(2026, 9, 5, -500_000, "На чорну картку", "Між своїми рахунками")]
    assert detect_recurring(rows, TODAY, KYIV) == []


def test_current_month_not_used_for_detection():
    rows = [at(2026, 9, 1, -10_000, "Netflix", "Підписки"), at(2026, 10, 1, -10_000, "Netflix", "Підписки")]
    assert detect_recurring(rows, TODAY, KYIV) == []


def pay(desc, amount, day):
    return SimpleNamespace(description=desc, amount=amount, day=day)


def test_upcoming_counts_unpaid_due_before_payday():
    payments = [pay("Андрій", 772_000, 17), pay("Netflix", 30_000, 3), pay("Spotify", 20_000, 8)]
    # 17-те — до зарплати 6.11 → рахуємо; 3.11 — теж до 6.11; 8.11 — вже після зарплати
    assert upcoming_total(payments, {}, TODAY, date(2026, 11, 6)) == 772_000 + 30_000


def test_upcoming_skips_already_paid():
    payments = [pay("Андрій", 772_000, 17)]
    assert upcoming_total(payments, {"Андрій": [(date(2026, 10, 9), 772_000)]}, TODAY, date(2026, 11, 6)) == 0


def test_long_period_counts_second_occurrence():
    payments = [pay("Андрій", 772_000, 17)]
    # сплачено 17.10, період затягнувся до 25.11 → 17.11 ще треба заплатити
    assert upcoming_total(payments, {"Андрій": [(date(2026, 10, 17), 772_000)]}, date(2026, 10, 20),
                          date(2026, 11, 25)) == 772_000


def test_two_occurrences_in_long_period_unpaid():
    assert upcoming_total([pay("X", 1_000, 12)], {}, TODAY, date(2026, 11, 20)) == 2_000


def test_upcoming_due_today_counts():
    assert upcoming_total([pay("X", 1_000, 11)], {}, TODAY, date(2026, 11, 6)) == 1_000


def test_new_recurring_needs_long_history():
    from datetime import date, datetime
    from types import SimpleNamespace as NS
    from zoneinfo import ZoneInfo
    from budget_bot.domain.analytics import TxRow
    from budget_bot.domain.recurring import new_recurring
    tz = ZoneInfo("Europe/Kyiv")

    def row(d, desc):
        return TxRow(int(datetime(d.year, d.month, d.day, 12, tzinfo=tz).timestamp()), -24_000, "Підписки", desc, 0)

    today = date(2026, 10, 12)
    old = NS(id=1, description="Spotify", confirmed=True, names=lambda: ["Spotify"])
    fresh = NS(id=2, description="Netflix", confirmed=None, names=lambda: ["Netflix", "NETFLIX.COM"])
    rejected = NS(id=3, description="Gym", confirmed=False, names=lambda: ["Gym"])
    rows = ([row(date(2026, m, 5), "Spotify") for m in range(5, 11)]
            + [row(date(2026, 8, 20), "NETFLIX.COM"), row(date(2026, 9, 20), "Netflix"), row(date(2026, 9, 1), "Gym")])
    assert new_recurring([old, fresh, rejected], rows, today, tz) == {2}
    assert new_recurring([old, fresh], rows[-3:], today, tz) == set()      # історії мало — нічого «нового»



def test_overdue_unpaid_stays_reserved_until_paid():
    payments = [pay("Андрій", 772_000, 17)]
    start, payday = date(2026, 10, 6), date(2026, 11, 6)
    assert upcoming_total(payments, {}, date(2026, 10, 18), payday, start) == 772_000          # прострочено
    late = {"Андрій": [(date(2026, 10, 20), 772_000)]}
    assert upcoming_total(payments, late, date(2026, 10, 21), payday, start) == 0


def test_small_transfer_to_same_name_does_not_close_payment():
    payments = [pay("Андрій", 772_000, 17)]
    assert upcoming_total(payments, {"Андрій": [(date(2026, 10, 10), 10_000)]}, TODAY, date(2026, 11, 6)) == 772_000
    split = {"Андрій": [(date(2026, 10, 15), 400_000), (date(2026, 10, 16), 372_000)]}
    assert upcoming_total(payments, split, TODAY, date(2026, 11, 6)) == 0


def test_paid_before_salary_closes_due_after_it():
    payments = [pay("Інтернет", 30_000, 7)]
    paid = {"Інтернет": [(date(2026, 10, 5), 30_000)]}
    assert upcoming_total(payments, paid, date(2026, 10, 6), date(2026, 11, 6), date(2026, 10, 6)) == 0


def test_partial_payment_reserves_only_the_rest():
    payments = [pay("Оренда", 1_000_000, 17)]
    half = {"Оренда": [(date(2026, 10, 15), 500_000)]}
    assert upcoming_total(payments, half, TODAY, date(2026, 11, 6)) == 500_000


def test_one_payment_closes_only_one_due():
    payments = [pay("Інтернет", 30_000, 5)]
    # вересневий рахунок сплачено пізно 25.09 — він не закриває ще й жовтневий строк 05.10
    paid = {"Інтернет": [(date(2026, 9, 25), 30_000)]}
    assert upcoming_total(payments, paid, date(2026, 10, 2), date(2026, 11, 1), date(2026, 9, 1)) == 30_000
