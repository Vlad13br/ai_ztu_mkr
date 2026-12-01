"""Порівняння ручного ведення з Monobank: збіг сум, допуск, пропуски, час."""
from datetime import date, datetime

from eval.compare_manual import TZ, Bank, Manual, match, report


def m(day: int, kop: int, entered_day: int | None = None) -> Manual:
    d = date(2026, 8, day)
    return Manual(d, datetime(2026, 8, entered_day or day, 20, 0, tzinfo=TZ), kop)


def b(day: int, kop: int, cat: str = "Продукти") -> Bank:
    return Bank(date(2026, 8, day), kop, cat)


def test_exact_match_allows_one_uah_and_two_days_once():
    manual = [m(10, 50_000)]
    bank = [b(11, 50_050), b(11, 50_050)]          # той самий запис не покриває дві покупки
    found, missed = match(bank, manual, lambda kop: 100)
    assert found == 1 and len(missed) == 1


def test_far_date_is_not_a_match():
    found, _ = match([b(20, 50_000)], [m(10, 50_000)], lambda kop: 100)
    assert found == 0


def test_report_counts_rounding_missed_and_time():
    manual = [m(3, 100_000), m(4, 25_000, entered_day=6), m(4, 30_000), m(4, 12_000)]
    bank = [b(3, 100_000), b(4, 24_950), b(5, 800, "Таксі й транспорт"), b(5, 900, "Таксі й транспорт")]
    text = report(manual, bank, seconds_per_entry=30)
    assert "**2 з 4 (50%)**" in text
    assert "Таксі й транспорт — 2" in text
    assert "≈2 хв за період" in text            # 4 записи × 30 с
    assert "Внесено того ж дня: 75%" in text
    assert "1 670" not in text                  # справжні суми приховані за замовчуванням
    assert "| Сума, умовні грн¹ | 131 859 | 100 000 |" in text   # 1670 / 1266.5 × 100 000
    assert "1 670" in report(manual, bank, seconds_per_entry=30, real_sums=True)
