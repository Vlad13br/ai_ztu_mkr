from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, tzinfo
from statistics import median

from budget_bot.domain.analytics import TxRow, spent_by_category
from budget_bot.domain.big import BIG_CATEGORIES, is_big
from budget_bot.domain.categories import CATEGORY_NAMES, INSTALLMENT, TAXES, is_excluded

THRESHOLDS = (50, 80, 100)
_ROUND = 10_000  # 100 грн
# ліміт має сенс лише для щоденного: великі й разові скачуть від 0 до тисяч, і місяць нічого не каже
LIMITED = tuple(c for c in CATEGORY_NAMES
                if not is_excluded(c) and c not in BIG_CATEGORIES and c not in (TAXES, INSTALLMENT))
BLOCK_DAYS = 30
BLOCKS = 3


def crossed_thresholds(spent: int, limit: int) -> list[int]:
    if limit <= 0:
        return []
    return [t for t in THRESHOLDS if spent * 100 >= limit * t]


def round_up(amount: int) -> int:
    return -(-amount // _ROUND) * _ROUND


def limit_spent(rows: Sequence[TxRow]) -> dict[str, int]:
    """Витрати проти лімітів — лише щоденні: переказ чи «Інше» від 1 000 грн — разове, у ліміт не йде."""
    return spent_by_category([r for r in rows if not is_big(r.category, r.amount)])


def category_spent(rows: Sequence[TxRow], category: str) -> int:
    return limit_spent(rows).get(category, 0)


def monthly_blocks(history: Sequence[TxRow], period_start: date, tz: tzinfo,
                   spend: Callable[[Sequence[TxRow]], dict[str, int]] = spent_by_category) -> list[dict[str, int]]:
    """Витрати по категоріях у 30-денних блоках перед періодом — лише в повністю покритих історією.
    spend=limit_spent — лише щоденні (основа автолімітів), типово — усі (звично для великих)."""
    if not history:
        return []
    oldest = min(r.time for r in history)
    blocks = []
    for i in range(BLOCKS):
        end = datetime.combine(period_start - timedelta(days=i * BLOCK_DAYS), time.min, tz)
        start = int((end - timedelta(days=BLOCK_DAYS)).timestamp())
        if oldest > start + 86_400:
            break
        blocks.append(spend([r for r in history if start <= r.time < int(end.timestamp())]))
    return blocks


def usual_monthly(blocks: Sequence[dict[str, int]], category: str) -> int | None:
    """Звично за місяць: медіана блоків (None — історії ще немає)."""
    if not blocks:
        return None
    return round_up(max(0, round(median(b.get(category, 0) for b in blocks))))


def auto_limits(blocks: Sequence[dict[str, int]]) -> dict[str, int]:
    limits = {}
    for category in LIMITED:
        usual = usual_monthly(blocks, category)
        if usual:
            limits[category] = usual
    return limits


def merge_limits(auto: dict[str, int], manual: dict[str, int]) -> dict[str, int]:
    """Ручний ліміт перекриває автоматичний (0 — ліміт вимкнено); ручні на великі категорії не діють."""
    merged = {**auto, **{c: v for c, v in manual.items() if c in LIMITED}}
    return {c: v for c, v in merged.items() if v > 0}


def is_limitable(category: str) -> bool:
    return category in LIMITED


def limit_rows(on_limit: dict[str, int], current: dict[str, int], blocks: Sequence[dict[str, int]],
               limits: dict[str, int], manual: dict[str, int]):
    """/limit: щоденні з лімітом (категорія, витрачено, ліміт, ручний?), великі (категорія, витрачено, звично)
    і вимкнені вручну. on_limit — витрачене проти лімітів (лише щоденне), current — усе витрачене."""
    daily = [(c, max(0, on_limit.get(c, 0)), limits[c], bool(manual.get(c))) for c in LIMITED if c in limits]
    big = [(c, max(0, current.get(c, 0)), usual_monthly(blocks, c)) for c in sorted(BIG_CATEGORIES - {INSTALLMENT})
           if current.get(c, 0) > 0]
    off = [c for c in LIMITED if manual.get(c) == 0]
    return sorted(daily, key=lambda r: -r[1]), sorted(big, key=lambda r: -r[1]), off
