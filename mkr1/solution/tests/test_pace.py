from budget_bot.domain.pace import crossed_upto, pace_threshold


def test_pace_fires_only_when_ahead_of_time():
    assert pace_threshold(53, 100, 14, 29) == 50            # 53% грошей за 48% часу
    assert pace_threshold(53, 100, 16, 29) is None          # 55% часу — у темпі
    assert pace_threshold(40, 100, 1, 29) is None           # поріг не пройдено


def test_pace_highest_threshold_once():
    assert pace_threshold(77, 100, 18, 29) == 75
    assert pace_threshold(77, 100, 18, 29, sent=[50, 75]) is None
    assert pace_threshold(94, 100, 24, 29, sent=[50, 75]) == 90
    assert crossed_upto(75) == [50, 75]


def test_pace_without_pool():
    assert pace_threshold(10, 0, 1, 29) is None
