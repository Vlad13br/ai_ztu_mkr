import re

from budget_bot.domain.categories import CATEGORY_NAMES, is_excluded

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{30,100}")


def looks_like_token(text: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(text.strip()))


def parse_payday(arg: str | None) -> int:
    day = int((arg or "").strip())
    if not 1 <= day <= 31:
        raise ValueError(arg)
    return day


def parse_quiet(arg: str | None) -> tuple[int, int]:
    parts = (arg or "").split()
    if len(parts) != 2:
        raise ValueError(arg)
    start, end = int(parts[0]), int(parts[1])
    if not (0 <= start <= 23 and 0 <= end <= 23):
        raise ValueError(arg)
    return start, end


# тисячі — лише групами по 3 цифри («3 000», «40 000»); «iphone 15 40000» — це 15 у назві, а не 1 540 000
_AMOUNT_RE = re.compile(r"(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,](\d{1,2}))?")
MAX_AMOUNT = 10_000_000_000   # 100 млн грн — більше вже помилка вводу (і не влізе в базу)


def parse_amount(arg: str | None) -> int:
    """«3000», «3 000», «2500,50» (грн) → копійки."""
    m = _AMOUNT_RE.fullmatch((arg or "").strip())
    if not m:
        raise ValueError(arg)
    kop = int(re.sub(r"\D", "", m.group(1))) * 100
    if m.group(2):
        kop += int(m.group(2).ljust(2, "0"))
    if kop > MAX_AMOUNT:
        raise ValueError(arg)
    return kop


def parse_limit_args(arg: str | None) -> tuple[str, int]:
    parts = (arg or "").split()
    if len(parts) < 2:
        raise ValueError(arg)
    # сума може бути з пробілом («2 000») — шукаємо першу межу, після якої решта парситься як сума
    for split in range(1, len(parts)):
        name, amount_raw = " ".join(parts[:split]), " ".join(parts[split:])
        try:
            amount = parse_amount(amount_raw)
        except ValueError:
            continue
        query = name.casefold().replace("'", "ʼ").replace("’", "ʼ")
        if len(query) < 2:
            raise ValueError(arg)
        matches = [c for c in CATEGORY_NAMES if not is_excluded(c) and query in c.casefold()]
        starts = [c for c in matches if c.casefold().startswith(query)]
        found = starts if len(starts) == 1 else matches
        if len(found) != 1:
            raise ValueError(arg)
        return found[0], amount
    raise ValueError(arg)


SALARY_PATTERN_MIN = 3


def parse_salary_pattern(arg: str | None) -> str:
    """Частина опису зарплати; «-» — очистити."""
    raw = (arg or "").strip().lower()
    if raw == "-":
        return ""
    if len(raw) < SALARY_PATTERN_MIN:
        raise ValueError(arg)
    return raw


def parse_savings(arg: str | None) -> tuple[str, int]:
    """«100$» / «$100» → ("usd", центи); «5000» → ("uah", коп.)."""
    raw = (arg or "").strip()
    if "$" in raw:
        return "usd", parse_amount(raw.replace("$", ""))
    return "uah", parse_amount(raw)


# число не всередині слова («ps5»); тисячі через пробіл; «к/k/тис» лише як окреме закінчення
_QUESTION_AMOUNT_RE = re.compile(r"(?<!\w)(\d+(?: \d{3})*)(?:[.,](\d{1,2}))?(?:\s*(к|k|тис)(?!\w))?",
                                 re.IGNORECASE)


_NOT_PRICE_UNITS = ("дн", "день", "тиж", "міс", "рік", "рок", "год", "хв", "сек", "раз", "%", "відсот", "шт")


# «що значить, що на картах 12 345 грн більше, ніж зп?» — питання-пояснення: суми в ньому не ціна покупки
_EXPLAIN_RE = re.compile(r"знач|означа|чому|чого |звідки|поясни|що це|шо це|що за |шо за |як так|різниц|"
                         r"більш[аеи]? ніж|менш[аеи]? ніж", re.IGNORECASE)
_BUY_INTENT_RE = re.compile(r"купи|купл|придба|замов|взяти|дозвол|можу|можна|вистачить|потягну|варто", re.IGNORECASE)


def parse_question_amount(text: str | None) -> int | None:
    """Ціна з питання: число біля «за/по/грн/к», інакше найбільше («iphone 15 за 40000» → 40 000).

    У питанні-поясненні без наміру купити («що значить ... 12 345 грн») ціни немає."""
    text = text or ""
    if _EXPLAIN_RE.search(text) and not _BUY_INTENT_RE.search(text):
        return None
    found = []
    for m in _QUESTION_AMOUNT_RE.finditer(text):
        kop = int(m.group(1).replace(" ", "")) * 100 + (int(m.group(2).ljust(2, "0")) if m.group(2) else 0)
        if m.group(3):
            kop *= 1000
        before = text[max(0, m.start() - 4):m.start()].lower()
        after = text[m.end():].lstrip().lower()
        marked = bool(m.group(3)) or any(w in before for w in ("за ", "по ")) or after.startswith(("грн", "₴", "uah"))
        if not m.group(3) and (after.startswith(_NOT_PRICE_UNITS) or text[:m.start()].lower().endswith("топ-")):
            continue   # «за 30 днів», «топ-3», «на 20%» — період/кількість, а не ціна
        if kop:
            found.append((marked, kop))
    if not found:
        return None
    return max(found)[1]

# «хочу купити взуття, за який ліміт шукати?» — питання про ціну покупки без суми
_PRICE_QUESTION_RE = re.compile(
    r"купи|купл|придба|шука|замов|взяти|за який ліміт|за яку ціну|на яку суму|яку суму|за скільки|"
    r"скільки (?:можу|можна|готов)|до якої суми|бюджет на (?!день)", re.IGNORECASE)


def is_price_question(text: str | None) -> bool:
    return bool(_PRICE_QUESTION_RE.search(text or ""))
