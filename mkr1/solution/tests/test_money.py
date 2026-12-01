from budget_bot.domain.money import fmt_uah, own_funds


def test_own_funds_subtracts_credit_limit():
    assert own_funds(1_500_000, 1_000_000) == 500_000


def test_own_funds_negative_when_using_credit():
    assert own_funds(800_000, 1_000_000) == -200_000


def test_fmt_uah_whole():
    assert fmt_uah(50_000) == "500 грн"


def test_fmt_uah_thousands_and_kopecks():
    assert fmt_uah(123_456) == "1 234,56 грн"


def test_fmt_uah_negative():
    assert fmt_uah(-95_000) == "-950 грн"


def test_fmt_uah_small():
    assert fmt_uah(5) == "0,05 грн"


def test_fmt_usd():
    from budget_bot.domain.money import fmt_usd
    assert fmt_usd(105_000) == "$1 050"
    assert fmt_usd(105_050) == "$1 050,50"
