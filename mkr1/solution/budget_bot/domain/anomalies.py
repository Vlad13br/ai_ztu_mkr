"""Відхилення у витратах: поточні 14 днів проти звичних 14-денних відрізків (медіана)."""
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import TRANSFERS, is_excluded, is_p2p
from budget_bot.domain.habits import one_off_threshold

WINDOW_DAYS = 14        # рівно 2 тижні — будні й вихідні зіставні
BASE_WINDOWS = 6        # 84 дні звичного рівня
MIN_BASE_WINDOWS = 3
MIN_TX = 4              # на 2–3 транзакціях висновків не робимо
MIN_ACTIVE = 3          # витрати були щонайменше в 3 базових відрізках — це звичка, а не рідкість
MIN_GROWTH = 0.3
MIN_EXTRA = 30_000      # 300 грн

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ie", "ж": "zh", "з": "z",
    "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh",
    "щ": "shch", "ь": "", "ю": "iu", "я": "ia", "ы": "y", "э": "e", "ё": "e", "ъ": "",
})
_VOWELS = set("aeiouy")


def shop_key(description: str) -> str:
    """Ключ магазину: «MAGAZYN GYRMAN» і «MAHAZYN HURMAN» — той самий (скелет приголосних, g → h)."""
    latin = " ".join(re.sub(r"[^a-z ]+", " ", description.lower().translate(_TRANSLIT)).split())
    key = " ".join(w for w in ("".join(c for c in word if c not in _VOWELS) for word in latin.replace("g", "h").split())
                   if w)
    # короткий скелет (< 4 літер) — надто легко збігається з чужим; тоді — просто латиницею
    return key if len(key.replace(" ", "")) >= 4 else latin or description.lower().strip()


@dataclass(frozen=True)
class Anomaly:
    kind: str                 # "category" | "shop"
    name: str                 # категорія або назва магазину
    category: str
    current: int              # коп. за поточні 14 днів
    usual: int                # медіана базових 14-денних відрізків
    count: int                # покупок у поточному відрізку
    top_shop: str | None = None   # для категорії — магазин, що дав найбільше зростання

    @property
    def extra(self) -> int:
        return self.current - self.usual

    @property
    def growth_pct(self) -> int:
        return round(self.extra * 100 / self.usual) if self.usual else 0

    @property
    def month_extra(self) -> int:
        return self.extra * 30 // WINDOW_DAYS


def _counted(r: TxRow, fixed: set[str]) -> bool:
    return (not is_excluded(r.category) and r.category != TRANSFERS and not is_p2p(r.mcc)
            and r.description not in fixed and not r.planned)


def find_anomalies(rows: Sequence[TxRow], today: date, tz: tzinfo,
                   fixed: set[str] = frozenset()) -> list[Anomaly]:
    """rows — уся історія за ~98 днів (виключені теж: за ними видно, звідки є дані)."""
    if not rows:
        return []
    day = lambda r: datetime.fromtimestamp(r.time, tz).date()  # noqa: E731
    first = min(day(r) for r in rows)
    base = [k for k in range(1, BASE_WINDOWS + 1)
            if today - timedelta(days=WINDOW_DAYS * (k + 1) - 1) >= first]
    if len(base) < MIN_BASE_WINDOWS:
        return []

    spend = [r for r in rows if _counted(r, fixed)]
    one_off = one_off_threshold([r for r in spend if r.amount < 0], tz)
    spend = [r for r in spend if one_off is None or -r.amount <= one_off]

    windows = BASE_WINDOWS + 1
    cats: dict = defaultdict(lambda: ([0] * windows, [0] * windows))
    shops: dict = defaultdict(lambda: ([0] * windows, [0] * windows))
    names: dict = defaultdict(Counter)
    for r in spend:
        k = (today - day(r)).days // WINDOW_DAYS
        if not 0 <= k <= BASE_WINDOWS:
            continue
        key = (r.category, shop_key(r.description))
        for series in (cats[r.category], shops[key]):
            series[0][k] -= r.amount
            series[1][k] += r.amount < 0
        names[key][r.description] += 1

    def usual_of(sums: list[int]) -> int:
        return int(median(sums[k] for k in base))

    def signal(sums: list[int], counts: list[int]) -> bool:
        usual = usual_of(sums)
        active = sum(1 for k in base if sums[k] > 0)
        return (counts[0] >= MIN_TX and active >= MIN_ACTIVE and usual > 0
                and sums[0] - usual >= max(MIN_EXTRA, usual * MIN_GROWTH))

    def shop_name(key) -> str:
        return names[key].most_common(1)[0][0]

    found: list[Anomaly] = []
    for cat, (sums, counts) in cats.items():
        if not signal(sums, counts):
            continue
        growth = {key: s[0] - usual_of(s) for key, (s, _) in shops.items() if key[0] == cat}
        top = max(growth, key=growth.get, default=None)
        found.append(Anomaly("category", cat, cat, sums[0], usual_of(sums), counts[0],
                             shop_name(top) if top and growth[top] > 0 else None))
    anomalous = {a.category for a in found}
    for key, (sums, counts) in shops.items():
        if key[0] not in anomalous and signal(sums, counts):
            found.append(Anomaly("shop", shop_name(key), key[0], sums[0], usual_of(sums), counts[0]))
    return sorted(found, key=lambda a: -a.extra)
