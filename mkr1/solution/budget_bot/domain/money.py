def own_funds(balance: int, credit_limit: int) -> int:
    """Власні гроші: баланс моно для кредитки включає кредитний ліміт."""
    return balance - credit_limit


def fmt_uah(kop: int) -> str:
    sign = "-" if kop < 0 else ""
    hrn, rest = divmod(abs(kop), 100)
    text = f"{hrn:,}".replace(",", " ")
    if rest:
        text += f",{rest:02d}"
    return f"{sign}{text} грн"


def fmt_usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    units, rest = divmod(abs(cents), 100)
    text = f"{units:,}".replace(",", " ")
    if rest:
        text += f",{rest:02d}"
    return f"{sign}${text}"
