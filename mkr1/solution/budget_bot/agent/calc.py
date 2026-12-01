"""Чисті обчислення для інструментів агента. Гроші рахує тільки код; суми на виході — у гривнях (int, вниз)."""
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from budget_bot.domain.analytics import TxRow, month_bounds
from budget_bot.domain.anomalies import shop_key
from budget_bot.domain.categories import is_excluded, is_p2p

PERIODS = ("this_week", "last_week", "this_month", "last_month", "last_30d", "last_90d")
HOUR_BUCKETS = (("до 9:00", 0, 9), ("9–12", 9, 12), ("12–17", 12, 17), ("17–22", 17, 22), ("після 22:00", 22, 24))
AMOUNT_BUCKETS = (("до 100 грн", 0, 10_000), ("100–300 грн", 10_000, 30_000), ("300–1000 грн", 30_000, 100_000),
                  ("від 1000 грн", 100_000, None))
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")
P2P_LABEL = "переказ людині"
_DAY = 86400


@dataclass(frozen=True)
class Filter:
    category: str | None = None
    shop: str | None = None


def _ts(d: date, tz: tzinfo | None) -> int:
    return int(datetime.combine(d, time.min, tzinfo=tz).timestamp())


def resolve_period(name: str, now: datetime, pay_start: date, prev_pay_start: date) -> tuple[int, int, str]:
    tz = now.tzinfo
    now_ts = int(now.timestamp())
    monday = now.date() - timedelta(days=now.weekday())
    if name == "this_week":
        return _ts(monday, tz), now_ts, "цей тиждень"
    if name == "last_week":
        return _ts(monday - timedelta(days=7), tz), _ts(monday, tz), "минулий тиждень"
    if name == "this_month":
        return _ts(pay_start, tz), now_ts, "цей бюджетний місяць"
    if name == "last_month":
        return _ts(prev_pay_start, tz), _ts(pay_start, tz), "минулий бюджетний місяць"
    if name == "last_30d":
        return now_ts - 30 * _DAY, now_ts, "останні 30 днів"
    if name == "last_90d":
        return now_ts - 90 * _DAY, now_ts, "останні 90 днів"
    if m := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", name):
        s, e = month_bounds(int(m[1]), int(m[2]), tz)
        return s, e, name
    raise ValueError(f"невідомий період: {name}")


def _counted(r: TxRow, fixed: set[str] | Sequence[str]) -> bool:
    return r.amount < 0 and not is_excluded(r.category) and r.description not in fixed and not r.planned


def _select(rows, start: int, end: int, flt: Filter, fixed) -> list[TxRow]:
    key = shop_key(flt.shop) if flt.shop else None
    p2p_asked = bool(flt.shop) and flt.shop.strip().lower() == P2P_LABEL

    def shop_ok(r: TxRow) -> bool:
        if key is None:
            return True
        if is_p2p(r.mcc):  # імена людей не можна відгадувати фільтром: лише через мітку
            return p2p_asked
        return shop_key(r.description) == key

    return [r for r in rows
            if start <= r.time < end and _counted(r, fixed)
            and (flt.category is None or r.category == flt.category) and shop_ok(r)]


def _kop(rs: list[TxRow]) -> int:
    return -sum(r.amount for r in rs)


def _label(r: TxRow) -> str:
    return P2P_LABEL if is_p2p(r.mcc) else r.description


def spend_summary(rows, start: int, end: int, flt: Filter, fixed) -> dict:
    rs = _select(rows, start, end, flt, fixed)
    kop = _kop(rs)
    return {"грн": kop // 100, "покупок": len(rs), "середній_чек_грн": kop // len(rs) // 100 if rs else 0,
            "даних_немає": not rs}


def compare(rows, a: tuple[int, int], b: tuple[int, int], flt: Filter, fixed) -> dict:
    ga = spend_summary(rows, a[0], a[1], flt, fixed)["грн"]
    gb = spend_summary(rows, b[0], b[1], flt, fixed)["грн"]
    pct = round((gb - ga) / ga * 100) if ga else 0
    return {"a_грн": ga, "b_грн": gb, "різниця_грн": gb - ga, "різниця_відсотків": pct}


def _hour_group(r: TxRow, tz: tzinfo) -> str:
    h = datetime.fromtimestamp(r.time, tz).hour
    return next(n for n, lo, hi in HOUR_BUCKETS if lo <= h < hi)


def _amount_group(r: TxRow) -> str:
    k = -r.amount
    return next(n for n, lo, hi in AMOUNT_BUCKETS if k >= lo and (hi is None or k < hi))


def _group_of(r: TxRow, by: str, tz: tzinfo) -> str:
    if by == "hour":
        return _hour_group(r, tz)
    if by == "weekday":
        return WEEKDAYS[datetime.fromtimestamp(r.time, tz).weekday()]
    if by == "shop":
        return shop_key(r.description) if not is_p2p(r.mcc) else P2P_LABEL
    if by == "category":
        return r.category
    if by == "amount":
        return _amount_group(r)
    raise ValueError(f"невідомий розріз: {by}")


def breakdown(rows, start: int, end: int, by: str, flt: Filter, fixed, tz: tzinfo) -> list[dict]:
    rs = _select(rows, start, end, flt, fixed)
    groups: dict[str, list[TxRow]] = defaultdict(list)
    for r in rs:
        groups[_group_of(r, by, tz)].append(r)
    total = _kop(rs)
    out = []
    for g, items in groups.items():
        name = g
        if by == "shop" and g != P2P_LABEL:
            name = max(items, key=lambda r: r.time).description
        out.append({"група": name, "грн": _kop(items) // 100, "покупок": len(items),
                    "частка_відсотків": round(_kop(items) / total * 100)})
    if by in ("shop", "category"):
        out.sort(key=lambda x: -x["грн"])
    else:
        order = {"hour": [n for n, _, _ in HOUR_BUCKETS], "weekday": list(WEEKDAYS),
                 "amount": [n for n, _, _ in AMOUNT_BUCKETS]}[by]
        out.sort(key=lambda x: order.index(x["група"]))
    return out


def top(rows, start: int, end: int, by: str, n: int, flt: Filter, fixed) -> list[dict]:
    if by not in ("shop", "category"):
        raise ValueError(f"top: невідомий розріз: {by}")
    return breakdown(rows, start, end, by, flt, fixed, None)[:max(n, 0)]


def purchases(rows, start: int, end: int, flt: Filter, fixed, tz: tzinfo, limit: int) -> list[dict]:
    rs = sorted(_select(rows, start, end, flt, fixed), key=lambda r: r.amount)[:max(0, min(limit, 20))]
    out = []
    for r in rs:
        dt = datetime.fromtimestamp(r.time, tz)
        out.append({"коли": f"{WEEKDAYS[dt.weekday()]} {dt:%d.%m %H:%M}", "грн": -r.amount // 100,
                    "магазин": _label(r)})
    return out


def what_if(rows, start: int, end: int, flt: Filter, fixed, tz: tzinfo, bucket: dict, share: float,
            cheaper_pct: int = 100) -> dict:
    rs = _select(rows, start, end, flt, fixed)
    if "hour" in bucket:
        rs = [r for r in rs if _hour_group(r, tz) == bucket["hour"]]
    if "weekday" in bucket:
        rs = [r for r in rs if WEEKDAYS[datetime.fromtimestamp(r.time, tz).weekday()] == bucket["weekday"]]
    sp = round(min(max(share, 0.0), 1.0) * 100)
    cp = min(max(cheaper_pct, 0), 100)
    kop = _kop(rs)
    period = max(end - start, _DAY)
    return {"покупок_у_бакеті": len(rs), "грн_у_бакеті": kop // 100,
            "економія_за_період_грн": kop * sp * cp // 1_000_000,
            "економія_на_місяць_грн": kop * sp * cp * 30 * _DAY // (1_000_000 * period),
            # +1 год: перехід на літній час не має «з'їдати» день
            "днів_у_періоді": (end - start + 3600) // _DAY}
