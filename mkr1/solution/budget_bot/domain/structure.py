"""Приховане зростання: витрати ростуть не «взагалі», а через дорожчий чек, частіші покупки,
дрібниці чи вихідні. Поточний період проти медіани трьох 30-денних відрізків перед ним."""
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.anomalies import shop_key
from budget_bot.domain.categories import TRANSFERS, is_excluded, is_p2p
from budget_bot.domain.money import fmt_uah

CHUNK_DAYS = 30
MIN_COUNT_NOW = 4
MIN_COUNT_USUAL = 3
MIN_EXTRA = 30_000        # 300 грн
MIN_GROWTH = 0.15
SMALL = 20_000            # до 200 грн — дрібна покупка
SMALL_FACTOR = 1.3
SMALL_MIN_MORE = 5
WEEKEND_PP = 0.10         # частка вихідних зросла на 10 п. п.
WEEKEND_MIN_EXTRA = 50_000


@dataclass(frozen=True)
class Shift:
    kind: str                 # check — дорожчий чек; count — частіше; small — дрібниці; weekend — вихідні
    name: str
    category: str | None
    count_now: int
    count_usual: float
    check_now: int
    check_usual: int
    month_delta: int          # скільки додатково за місяць
    share_now: float = 0.0
    share_usual: float = 0.0


def is_counted(r: TxRow, fixed: set[str] = frozenset()) -> bool:
    return (r.amount < 0 and not is_excluded(r.category) and r.category != TRANSFERS and not is_p2p(r.mcc)
            and r.description not in fixed and not r.planned)


def _stats(rows: Sequence[TxRow], key) -> dict:
    out: dict = defaultdict(lambda: [0, 0])
    for r in rows:
        out[key(r)][0] += 1
        out[key(r)][1] -= r.amount
    return out


def structure_shifts(rows: Sequence[TxRow], history: Sequence[TxRow], start_ts: int, period_days: int,
                     tz: tzinfo, fixed: set[str] = frozenset()) -> list[Shift]:
    chunks = [[r for r in history if start_ts - (i + 1) * CHUNK_DAYS * 86_400 <= r.time
               < start_ts - i * CHUNK_DAYS * 86_400] for i in range(3)]
    if not all(chunks):
        return []   # потрібні всі три відрізки — інакше «звичного» не знаємо
    scale = period_days / CHUNK_DAYS
    per_month = lambda v: int(v * 30 / max(1, period_days))  # noqa: E731
    now = [r for r in rows if is_counted(r, fixed)]
    base = [[r for r in c if is_counted(r, fixed)] for c in chunks]

    def usual(stats: list[dict], key) -> tuple[float, float]:
        return (median(s[key][0] if key in s else 0 for s in stats) * scale,
                median(s[key][1] if key in s else 0 for s in stats) * scale)

    def shift(name: str, category: str, now_stats: dict, base_stats: list[dict], key) -> Shift | None:
        count_now, sum_now = now_stats.get(key, (0, 0))
        count_usual, sum_usual = usual(base_stats, key)
        if count_now < MIN_COUNT_NOW or count_usual < MIN_COUNT_USUAL or sum_usual <= 0:
            return None
        extra = sum_now - sum_usual
        if extra < max(MIN_EXTRA, sum_usual * MIN_GROWTH):
            return None
        check_now, check_usual = sum_now / count_now, sum_usual / count_usual
        by_check = (check_now - check_usual) * count_now
        by_count = (count_now - count_usual) * check_usual
        if by_check >= by_count and check_now >= check_usual * (1 + MIN_GROWTH):
            kind = "check"
        elif by_count > by_check and count_now >= count_usual * (1 + MIN_GROWTH):
            kind = "count"
        else:
            return None
        return Shift(kind, name, category, count_now, round(count_usual, 1), int(check_now), int(check_usual),
                     per_month(extra))

    found: list[Shift] = []
    cat_now, cat_base = _stats(now, lambda r: r.category), [_stats(b, lambda r: r.category) for b in base]
    for category in cat_now:
        if s := shift(category, category, cat_now, cat_base, category):
            found.append(s)
    flagged = {s.category for s in found}
    shop = lambda r: (r.category, shop_key(r.description))  # noqa: E731
    shop_now, shop_base = _stats(now, shop), [_stats(b, shop) for b in base]
    names: dict = defaultdict(lambda: defaultdict(int))
    for r in now:
        names[shop(r)][r.description] += 1
    for key in shop_now:
        if key[0] not in flagged:
            name = max(names[key], key=names[key].get)
            if s := shift(name, key[0], shop_now, shop_base, key):
                found.append(s)

    small_now = [r for r in now if -r.amount <= SMALL]
    small_count_usual, small_sum_usual = usual([_stats([r for r in b if -r.amount <= SMALL], lambda r: 0)
                                                for b in base], 0)
    small_sum_now = -sum(r.amount for r in small_now)
    if (len(small_now) >= small_count_usual * SMALL_FACTOR and len(small_now) - small_count_usual >= SMALL_MIN_MORE
            and small_sum_now > small_sum_usual):
        found.append(Shift("small", "Дрібні покупки", None, len(small_now), round(small_count_usual, 1), 0, 0,
                           per_month(small_sum_now - small_sum_usual)))

    def weekend(rs: Sequence[TxRow]) -> tuple[int, int]:
        total = -sum(r.amount for r in rs)
        return -sum(r.amount for r in rs if datetime.fromtimestamp(r.time, tz).weekday() >= 5), total

    we_now, total_now = weekend(now)
    base_we = [weekend(b) for b in base]
    share_now = we_now / total_now if total_now else 0.0
    share_usual = median(w / t if t else 0.0 for w, t in base_we)
    we_usual = median(w for w, _ in base_we) * scale
    if share_now - share_usual >= WEEKEND_PP and we_now - we_usual >= WEEKEND_MIN_EXTRA:
        found.append(Shift("weekend", "Вихідні", None, 0, 0, 0, 0, per_month(we_now - we_usual),
                           round(share_now, 2), round(share_usual, 2)))
    return sorted(found, key=lambda s: -s.month_delta)


def _uah(kop: float) -> str:
    kop = int(kop)
    return fmt_uah(kop - kop % 100)


def describe(s: Shift) -> str:
    """Людський опис без HTML (екранування — на стороні показу)."""
    tail = f"~+{_uah(s.month_delta)}/міс"
    if s.kind == "small":
        return f"Дрібних покупок (до 200 грн): {round(s.count_usual)} → {s.count_now} — {tail}"
    if s.kind == "weekend":
        return f"Вихідні: {round(s.share_usual * 100)}% → {round(s.share_now * 100)}% витрат — {tail}"
    name = s.name if s.name == s.category else f"«{s.name}» ({s.category})"
    same_count = abs(s.count_now - s.count_usual) <= s.count_usual * MIN_GROWTH
    if s.kind == "check":
        pct = round((s.check_now - s.check_usual) * 100 / s.check_usual)
        count = (f"покупок стільки ж ({s.count_now})" if same_count
                 else f"покупок {round(s.count_usual)} → {s.count_now}")
        return f"{name}: {count}, але середній чек {_uah(s.check_usual)} → {_uah(s.check_now)} (+{pct}%) — {tail}"
    same_check = abs(s.check_now - s.check_usual) <= s.check_usual * MIN_GROWTH
    check = (f"чек той самий (~{_uah(s.check_usual)})" if same_check
             else f"чек {_uah(s.check_usual)} → {_uah(s.check_now)}")
    return f"{name}: {check}, але покупок {round(s.count_usual)} → {s.count_now} — {tail}"
