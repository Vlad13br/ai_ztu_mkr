from budget_bot.domain.big import is_big


def test_is_big_by_category_and_large_transfer():
    assert is_big("Одяг і взуття", -5_000) and is_big("Дім", 20_000)          # і повернення теж
    assert not is_big("Продукти", -500_000) and not is_big("Кафе й ресторани", -300_000)
    assert is_big("Перекази людям", -100_000) and not is_big("Перекази людям", -99_900)
    assert is_big("Інше", -250_000) and not is_big("Інше", -10_000)


def test_care_is_big_haircut_is_periodic_not_daily():
    assert is_big("Догляд", -50_000) and is_big("Догляд", -110_000)
