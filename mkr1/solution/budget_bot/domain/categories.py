from collections.abc import Sequence
from dataclasses import dataclass

GROCERIES = "Продукти"
CAFES = "Кафе й ресторани"
DELIVERY = "Доставка їжі"
TAXI = "Таксі й транспорт"
FUEL = "Авто й пальне"
TRAVEL = "Подорожі"
SUBSCRIPTIONS = "Підписки"
SHOPPING = "Покупки"
ENTERTAINMENT = "Розваги"
HEALTH = "Здоровʼя"
UTILITIES = "Комуналка й звʼязок"
CASH = "Зняття готівки"
TRANSFERS = "Перекази людям"
SPORT = "Спорт"
CARE = "Догляд"
GIFTS = "Подарунки"
INSTALLMENT = "Розстрочка"
CLOTHES = "Одяг і взуття"
HOME = "Дім"
TAXES = "Податки"
OTHER = "Інше"
SAVINGS = "Відкладено"
OWN_TRANSFER = "Між своїми рахунками"
INCOME = "Надходження"

CATEGORIES: dict[str, str] = {
    GROCERIES: "mandatory",
    CAFES: "discretionary",
    DELIVERY: "discretionary",
    TAXI: "discretionary",
    FUEL: "mandatory",
    TRAVEL: "discretionary",
    SUBSCRIPTIONS: "discretionary",
    SHOPPING: "discretionary",
    ENTERTAINMENT: "discretionary",
    HEALTH: "mandatory",
    UTILITIES: "mandatory",
    CASH: "discretionary",
    TRANSFERS: "mandatory",
    SPORT: "discretionary",
    CARE: "discretionary",
    GIFTS: "discretionary",
    INSTALLMENT: "mandatory",
    CLOTHES: "discretionary",
    HOME: "discretionary",
    TAXES: "excluded",  # податки ФОП платить бухгалтер — до особистих витрат не належать
    OTHER: "discretionary",
    SAVINGS: "excluded",
    OWN_TRANSFER: "excluded",
    INCOME: "excluded",
}
CATEGORY_NAMES: list[str] = list(CATEGORIES)

EMOJI: dict[str, str] = {
    GROCERIES: "🛒", CAFES: "☕", DELIVERY: "🛵", TAXI: "🚕", FUEL: "⛽",
    TRAVEL: "✈️", SUBSCRIPTIONS: "🔁", SHOPPING: "🛍", ENTERTAINMENT: "🎮",
    HEALTH: "💊", UTILITIES: "💡", CASH: "🏧", TRANSFERS: "👤", SPORT: "🏋️", CARE: "💈", GIFTS: "🎁",
    INSTALLMENT: "💳", CLOTHES: "👕", HOME: "🏠", TAXES: "🧾", OTHER: "📦",
    SAVINGS: "💰", OWN_TRANSFER: "🔄", INCOME: "💵",
}

_MCC_EXACT: dict[int, str] = {
    **dict.fromkeys([5411, 5412, 5422, 5441, 5451, 5462, 5499], GROCERIES),
    **dict.fromkeys([5812, 5813, 5814], CAFES),
    **dict.fromkeys([4111, 4112, 4121, 4131, 4789, 7523], TAXI),
    **dict.fromkeys([5541, 5542, 5532, 5533, 7538, 7542], FUEL),
    **dict.fromkeys([4511, 4722, 7011], TRAVEL),
    **dict.fromkeys([4899, 5735, 5815, 5817, 5818], SUBSCRIPTIONS),
    **dict.fromkeys([5310, 5311, 5331, 5399, 5732, 5734, 5942, 5945, 5977,
                     5992, 5999, 5964], SHOPPING),
    **dict.fromkeys([5611, 5621, 5631, 5641, 5651, 5655, 5661, 5691, 5699], CLOTHES),
    **dict.fromkeys([5200, 5251, 5712, 5719, 5722], HOME),
    **dict.fromkeys([5940, 5941, 7941, 7997], SPORT),
    **dict.fromkeys([7230, 7297, 7298], CARE),
    **dict.fromkeys([5816, 7832, 7922, 7929, 7991, 7994, 7996, 7999], ENTERTAINMENT),
    **dict.fromkeys([5912, 8011, 8021, 8031, 8042, 8043, 8049, 8062, 8071, 8099], HEALTH),
    **dict.fromkeys([4814, 4816, 4900], UTILITIES),
    **dict.fromkeys([6010, 6011], CASH),
    9311: TAXES,
}
_TRANSFER_MCC = {4829, 6012, 6536, 6537, 6538, 6540}

_TEXT_HINTS: list[tuple[str, str]] = [
    ("glovo", DELIVERY), ("bolt food", DELIVERY), ("uber eats", DELIVERY), ("rocket", DELIVERY),
    ("netflix", SUBSCRIPTIONS), ("spotify", SUBSCRIPTIONS), ("youtube", SUBSCRIPTIONS),
    ("megogo", SUBSCRIPTIONS), ("sweet.tv", SUBSCRIPTIONS), ("apple.com/bill", SUBSCRIPTIONS),
    ("openai", SUBSCRIPTIONS), ("chatgpt", SUBSCRIPTIONS), ("claude", SUBSCRIPTIONS),
    ("гу дпс", TAXES), ("гук у", TAXES),
    ("gymbeam", SPORT), ("fitnes", SPORT), ("sportyvnyy", SPORT),
    ("uber", TAXI), ("bolt", TAXI), ("uklon", TAXI),
]
# Евристика: точні формати описів моно для своїх переказів не задокументовані.
_OWN_TRANSFER_PREFIXES = ("на білу картку", "з білої картки", "на чорну картку", "з чорної картки",
                          "на свою картку", "зі своєї картки", "на картку monobank", "з картки monobank",
                          "з гривневого рахунку", "на гривневий рахунок", "з доларового рахунку",
                          "на доларовий рахунок", "переказ між власними рахунками")
# магазини-«посередники», де щоразу різне: питаємо категорію, але не пропонуємо запамʼятати
_GENERIC_MERCHANTS = ("нова пошта", "nova poshta", "wayforpay", "liqpay", "portmone", "prom.ua", "rozetka",
                      "easypay", "ipay", "fondy", "platon")
# надходження, про джерело яких не питаємо: кешбек і скасування покупок
INCOME_SKIP_PREFIXES = ("виведення кешбеку", "скасування")


@dataclass(frozen=True)
class Rule:
    field: str
    pattern: str
    category: str


@dataclass(frozen=True)
class TxText:
    amount: int
    mcc: int
    original_mcc: int
    description: str
    counter_name: str | None = None
    comment: str | None = None


def _mcc_category(mcc: int) -> str | None:
    if mcc in _MCC_EXACT:
        return _MCC_EXACT[mcc]
    if 3000 <= mcc <= 3999:
        return TRAVEL
    return None


def _jar_category(tx: TxText, jar_titles: Sequence[str]) -> str | None:
    desc = tx.description.lower()
    mentions_jar = "банк" in desc and (desc.startswith(("на банку", "з банки", "у банку"))
                                       or any(t.lower() in desc for t in jar_titles if t))
    if not mentions_jar:
        return None
    return SAVINGS if tx.amount < 0 else OWN_TRANSFER


def matched_rule(tx: TxText, rules: Sequence[Rule]) -> Rule | None:
    for rule in rules:
        if rule.category == INCOME and tx.amount < 0:
            continue   # «це дохід від Івана» не робить переказ Івану доходом
        value = getattr(tx, rule.field, None) or ""
        if rule.pattern and rule.pattern in value.lower():
            return rule
    return None


def is_generic_merchant(description: str) -> bool:
    desc = (description or "").lower()
    return any(g in desc for g in _GENERIC_MERCHANTS)


def categorize(tx: TxText, rules: Sequence[Rule] = (), jar_titles: Sequence[str] = ()) -> str:
    rule = matched_rule(tx, rules)
    if rule is not None:
        return rule.category

    jar = _jar_category(tx, jar_titles)
    if jar:
        return jar
    desc = tx.description.lower()
    if desc.startswith(_OWN_TRANSFER_PREFIXES):
        return OWN_TRANSFER

    hinted = next((cat for hint, cat in _TEXT_HINTS if hint in desc), None)
    by_mcc = _mcc_category(tx.mcc) or _mcc_category(tx.original_mcc)

    if tx.amount > 0:
        if desc.startswith("скасування"):
            # скасування — мінус покупка в її ж категорії, а не дохід (інакше покупка лишається в витратах)
            return hinted or by_mcc or (TRANSFERS if tx.mcc in _TRANSFER_MCC else OTHER)
        # повернення коштів лишається в категорії покупки, решта — надходження
        return hinted or (by_mcc if by_mcc and by_mcc != CASH else INCOME)

    if hinted:
        return hinted
    if by_mcc:
        return by_mcc
    if tx.mcc in _TRANSFER_MCC:
        return TRANSFERS
    return OTHER


def is_excluded(category: str) -> bool:
    return CATEGORIES.get(category) == "excluded"


def is_p2p(mcc: int) -> bool:
    """Переказ людині (опис = ім'я) — незалежно від того, в яку категорію його перенесли."""
    return mcc in _TRANSFER_MCC


def is_internal_transfer(description: str) -> bool:
    """Переказ між рахунками Monobank, які бачить бот (ФОП ↔ black, долари → гривні) — гроші лишаються в полі зору."""
    return (description or "").lower().startswith(_OWN_TRANSFER_PREFIXES)
