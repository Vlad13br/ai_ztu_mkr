def plural(n: int, forms: tuple[str, str, str]) -> str:
    """Українська множина: (1 покупка, 2 покупки, 5 покупок)."""
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]
