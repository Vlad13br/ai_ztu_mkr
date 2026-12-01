"""Перевірка цифр: у тексті агента мають бути лише числа з результатів інструментів."""
import re

_L = "а-яіїєґa-z"
_CUR = (r"(?!\s*(?:грн|₴|uah|usd|\$|€|%|тис|млн|мільйон|мільярд|долар|дол|грив|млрд)"
        rf"|[кk](?![{_L}]))")
_TIME = r"(?<![\d.,:])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])"
_ISO = r"(?<![\d.,-])\d{4}-\d{2}-\d{2}(?![\d-])"
_DATE = (r"(?<![\d.,])(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])(?:\.\d{2,4})?(?![\d.,]*\d)" + _CUR)
_NUM = (r"(?<![\d.,])(?:[1-9]\d{0,2}(?:[   ]\d{3})+(?!\d)"
        r"|[1-9]\d{0,2}(?:,\d{3})+(?!\d)"
        r"|[1-9]\d{0,2}(?:\.\d{3})+(?!\d)"
        r"|\d+(?:[.,]\d+)?)"
        rf"(?P<scale>\s*(?:тис(?:яч\w*)?\.?|млн\.?|млрд\.?|мільйон\w*|мільярд\w*)|\s?[кk](?![{_L}]))?")
_TOKEN = re.compile(rf"(?P<skip>{_TIME}|{_ISO}|{_DATE})|(?P<num>{_NUM})", re.IGNORECASE)
_SEP = re.compile(r"[ \t]*[–—-][ \t]*")


def _value(raw: str, scale: str | None) -> float:
    digits = re.sub(r"[   ]", "", raw)
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", digits):
        digits = digits.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", digits):
        digits = digits.replace(".", "")
    value = float(digits.replace(",", "."))
    if scale:
        s = scale.strip().lower()
        value *= 1e9 if s.startswith(("мільярд", "млрд")) else 1e6 if s.startswith(("млн", "мільйон")) else 1000
    return value


def numbers_in(text: str, small_ok: int = 12) -> list[float]:
    """Числа з тексту; дати/час пропускаються; у діапазоні «2–3» відкидаються лише малі краї."""
    toks = []
    for m in _TOKEN.finditer(text):
        if m.group("num") is None:
            continue
        raw = m.group("num")
        if m.group("scale"):
            raw = raw[: len(raw) - len(m.group("scale"))]
        toks.append((m.start(), m.end(), _value(raw, m.group("scale"))))
    out = []
    for i, (start, end, value) in enumerate(toks):
        in_range = (i > 0 and _SEP.fullmatch(text[toks[i - 1][1]:start]) is not None) or \
                   (i + 1 < len(toks) and _SEP.fullmatch(text[end:toks[i + 1][0]]) is not None)
        if in_range and value <= small_ok:
            continue
        out.append(value)
    return out


def unsupported(text: str, allowed: set[float], small_ok: int = 12) -> list[float]:
    return [a for a in numbers_in(text, small_ok)
            if a > small_ok and not any(abs(a - b) <= max(1, 0.05 * b) for b in allowed)]
