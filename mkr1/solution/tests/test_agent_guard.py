from budget_bot.agent.guard import numbers_in, unsupported


def test_guard_numbers():
    assert numbers_in("14 з 18 поїздок до 9:00, мінус ~1 400 грн (82%) 03.11") == [14, 18, 1400, 82]
    assert numbers_in("2633 і 12,5") == [2633, 12.5]
    assert unsupported("мінус ~900 грн/міс", {870.0}) == []
    assert unsupported("мінус ~1 250 грн", {870.0}) == [1250]
    assert unsupported("2–3 рази на тиждень", set()) == []
    assert unsupported("2-3 рази, о 8:12", set()) == []
    assert unsupported("всього 7 разів", set()) == []
    assert unsupported("1 500 грн", {1500.0}) == []


def test_guard_rejects_invented_money():
    for text, bad in [("87.50 грн", 87.5), ("1105.50 грн", 1105.5), ("9.999 грн", 9999),
                      ("5000–7000 грн на місяць", 5000), ("Разом 500\n- 9999 грн кафе", 9999),
                      ("1 400–1 600 грн", 1600), ("Ти витратив 9,999 грн", 9999),
                      ("~9 тис. грн", 9000), ("1,5 тис грн", 1500), ("2 млн грн", 2_000_000),
                      ("20.11 грн", 20.11), ("- 9999", 9999)]:
        assert bad in unsupported(text, {500.0}), text
    assert numbers_in("1 400–1 600 грн") == [1400, 1600]
    assert numbers_in("- 9999") == [9999]


def test_guard_positives_still_pass():
    for text in ["до 9:00", "03.11", "2–3 рази", "о 23:59", "2026-11-03"]:
        assert unsupported(text, set()) == [], text
    assert unsupported("~900", {870.0}) == []
    assert unsupported("1 400 грн", {1400.0}) == []
    assert unsupported("1 400–1 600 грн", {1400.0, 1600.0}) == []


def test_guard_flags_dotted_decimals_with_scale_or_currency():
    for text in ["1.5 тис грн", "12.5 тис", "2.5 млн грн", "3.11 тис", "15.11 доларів", "25.12 гривень",
                 "5к", "1,5к", "1.5k", "5 к грн", "2 млрд грн", "3 мільярди"]:
        assert unsupported(text, set()), text
    assert numbers_in("1.5 тис грн") == [1500] and numbers_in("3.11 тис") == [3110]
    assert numbers_in("5к") == [5000] and numbers_in("1.5k") == [1500]


def test_guard_scale_non_regression():
    assert numbers_in("5 кав, 3 кг продуктів") == [5, 3]
    assert unsupported("5 кав, 3 кг продуктів, 03.11, до 9:00, 5 кав", set()) == []
