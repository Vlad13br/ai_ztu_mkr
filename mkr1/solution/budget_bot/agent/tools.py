"""Інструменти агента: схеми для OpenAI і ToolBox, що виконує виклики моделі. Гроші рахує тільки код."""
import json
import logging
import math
import re
from datetime import datetime

from budget_bot.agent import calc
from budget_bot.agent.calc import HOUR_BUCKETS, PERIODS, WEEKDAYS, Filter
from budget_bot.budget import budget_snapshot
from budget_bot.coach import _scrub
from budget_bot.db import repo
from budget_bot.domain.analysis import previous_period
from budget_bot.domain.anomalies import find_anomalies
from budget_bot.domain.categories import CATEGORY_NAMES
from budget_bot.domain.forecast import pay_period
from budget_bot.domain.leads import Lead, find_leads
from budget_bot.domain.structure import structure_shifts
from budget_bot.domain.verdict import purchase_verdict

log = logging.getLogger(__name__)
DAY = 86_400
HISTORY_DAYS = 180
BY = ["hour", "weekday", "shop", "category", "amount"]
PERIOD_HINT = "; або місяць «РРРР-ММ»"


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or [],
                       "additionalProperties": False}}}


_PERIOD = {"type": "string", "description": "Період: " + ", ".join(PERIODS) + PERIOD_HINT}
_CATEGORY = {"type": "string", "enum": CATEGORY_NAMES, "description": "Фільтр за категорією"}
_SHOP = {"type": "string", "description": "Фільтр за магазином (назва)"}
_BY = {"type": "string", "enum": BY, "description": "Розріз"}
_FILTERS = {"category": _CATEGORY, "shop": _SHOP}

TOOL_SCHEMAS: list[dict] = [
    _tool("spend_summary", "Скільки витрачено за період: сума, кількість покупок, середній чек.",
          {"period": _PERIOD, **_FILTERS}, ["period"]),
    _tool("compare_periods", "Порівняти витрати двох періодів (a — база, b — з чим порівнюємо).",
          {"period_a": _PERIOD, "period_b": _PERIOD, **_FILTERS}, ["period_a", "period_b"]),
    _tool("breakdown", "Розклад витрат за годиною, днем тижня, магазином, категорією чи розміром чека.",
          {"period": _PERIOD, "by": _BY, **_FILTERS}, ["period", "by"]),
    _tool("top", "Топ магазинів або категорій за витратами.",
          {"period": _PERIOD, "by": {"type": "string", "enum": ["shop", "category"]},
           "n": {"type": "integer", "minimum": 1, "maximum": 20}, **_FILTERS}, ["period", "by"]),
    _tool("list_purchases", "Найбільші покупки за період (до 20).",
          {"period": _PERIOD, "limit": {"type": "integer", "minimum": 1, "maximum": 20}, **_FILTERS}, ["period"]),
    _tool("what_if", "Скільки заощадиш, якщо скоротити частку витрат у вибраному зрізі (година, день тижня).",
          {"period": _PERIOD, **_FILTERS,
           "hour": {"type": "string", "enum": [n for n, _, _ in HOUR_BUCKETS]},
           "weekday": {"type": "string", "enum": list(WEEKDAYS)},
           "share": {"type": "number", "minimum": 0, "maximum": 1, "description": "Яку частку покупок прибрати"},
           "cheaper_pct": {"type": "integer", "minimum": 0, "maximum": 100,
                           "description": "На скільки відсотків дешевше замінити (100 = прибрати зовсім)"}},
          ["period", "share"]),
    _tool("budget_status", "Стан бюджету до зарплати: скільки можна витратити, темп, подушка.", {}),
    _tool("purchase_verdict", "Чи вкладається покупка в бюджет.",
          {"amount_uah": {"type": "number", "minimum": 1, "description": "Сума покупки, грн"}}, ["amount_uah"]),
    _tool("leads", "Де витрати зросли проти звичного (до 5 зачіпок для порад).", {}),
]


def _numbers(value, out: set[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(float(value))
    elif isinstance(value, str):   # підписи груп «17–22», «100–300 грн» — це теж дані інструмента
        out.update(float(n) for n in re.findall(r"\d+", value))
    elif isinstance(value, dict):
        for k, v in value.items():
            out.update(float(n) for n in re.findall(r"\d+", str(k)))   # «за_14_днів_грн» → 14 теж факт
            _numbers(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _numbers(v, out)


class _Bad(Exception):
    def __init__(self, message: str, allowed: list):
        super().__init__(message)
        self.allowed = allowed


class ToolBox:
    def __init__(self, ctx, user_id: int, now: datetime):
        self.ctx, self.user_id, self.now = ctx, user_id, now
        self.numbers: set[float] = set()
        self._data: dict | None = None

    async def _load(self) -> dict:
        if self._data is None:
            now_ts = int(self.now.timestamp())
            async with self.ctx.session_factory() as s:
                user = await repo.get_or_create_user(s, self.user_id)
                rows = await repo.tx_rows(s, self.user_id, now_ts - HISTORY_DAYS * DAY, now_ts + 1)
                fixed = await repo.fixed_descriptions(s, self.user_id)
                overrides = await repo.group_overrides(s, self.user_id)
                salary = await repo.salary_dates(s, user, self.ctx.tz)
                snap = await budget_snapshot(s, user, self.now, await self.ctx.rates.get())
            start = pay_period(self.now.date(), salary, user.payday).start
            prev_start, _ = previous_period(self.now.date(), salary, user.payday)
            self._data = {"rows": rows, "fixed": fixed, "overrides": overrides, "snap": snap,
                          "pay_start": start, "prev_start": prev_start}
        return self._data

    async def _period(self, name) -> tuple[int, int]:
        d = await self._load()
        try:
            s, e, _ = calc.resolve_period(str(name), self.now, d["pay_start"], d["prev_start"])
        except ValueError as exc:
            raise _Bad(str(exc), list(PERIODS)) from exc
        return s, e

    @staticmethod
    def _filter(a: dict) -> Filter:
        cat = a.get("category")
        if cat is not None and cat not in CATEGORY_NAMES:
            raise _Bad(f"невідома категорія: {cat}", CATEGORY_NAMES)
        shop = a.get("shop")
        if shop is not None and not isinstance(shop, str):
            raise _Bad("shop має бути рядком", [])
        return Filter(category=cat, shop=shop)

    @staticmethod
    def _num(a: dict, key: str, lo: float, hi: float, default: float | None = None) -> float:
        v = a.get(key, default)
        if v is None:
            raise _Bad(f"потрібен аргумент {key}", [f"{key}: число від {lo} до {hi}"])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
            raise _Bad(f"{key} має бути числом від {lo} до {hi}", [f"{key}: число від {lo} до {hi}"])
        return v

    @staticmethod
    def _choice(a: dict, key: str, allowed: list) -> str:
        v = a.get(key)
        if v not in allowed:
            raise _Bad(f"невідоме значення {key}: {v}", allowed)
        return v

    async def call(self, name: str, arguments: str) -> dict:
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return {"помилка": "аргументи мають бути JSON-об'єктом", "дозволено": []}
        handler = getattr(self, f"_t_{name}", None) if name in {t["function"]["name"] for t in TOOL_SCHEMAS} else None
        if handler is None:
            return {"помилка": f"невідомий інструмент: {name}",
                    "дозволено": [t["function"]["name"] for t in TOOL_SCHEMAS]}
        try:
            result = await handler(args)
        except _Bad as e:
            return {"помилка": str(e), "дозволено": e.allowed}
        except Exception as e:   # страховка: збій інструмента не має валити агента
            log.exception("tool %s failed", name)
            return {"помилка": f"не вдалося виконати {name}: {type(e).__name__}", "дозволено": []}
        if isinstance(result, list):
            result = {"список": result}
        result = _scrub(result)
        _numbers(result, self.numbers)
        # період, який запитала модель («last_30d» → «за 30 днів»), — теж факт; числові аргументи не беремо
        _numbers([v for v in args.values() if isinstance(v, str)], self.numbers)
        return result

    async def _t_spend_summary(self, a: dict) -> dict:
        d = await self._load()
        s, e = await self._period(a.get("period"))
        return calc.spend_summary(d["rows"], s, e, self._filter(a), d["fixed"])

    async def _t_compare_periods(self, a: dict) -> dict:
        d = await self._load()
        pa, pb = await self._period(a.get("period_a")), await self._period(a.get("period_b"))
        return calc.compare(d["rows"], pa, pb, self._filter(a), d["fixed"])

    async def _t_breakdown(self, a: dict) -> dict:
        d = await self._load()
        by = self._choice(a, "by", BY)
        s, e = await self._period(a.get("period"))
        return calc.breakdown(d["rows"], s, e, by, self._filter(a), d["fixed"], self.ctx.tz)

    async def _t_top(self, a: dict) -> dict:
        d = await self._load()
        by = self._choice(a, "by", ["shop", "category"])
        s, e = await self._period(a.get("period"))
        return calc.top(d["rows"], s, e, by, int(self._num(a, "n", 1, 20, 5)), self._filter(a), d["fixed"])

    async def _t_list_purchases(self, a: dict) -> dict:
        d = await self._load()
        s, e = await self._period(a.get("period"))
        return calc.purchases(d["rows"], s, e, self._filter(a), d["fixed"], self.ctx.tz, int(self._num(a, "limit", 1, 20, 10)))

    async def _t_what_if(self, a: dict) -> dict:
        d = await self._load()
        s, e = await self._period(a.get("period"))
        bucket = {}
        if a.get("hour") is not None:
            bucket["hour"] = self._choice(a, "hour", [n for n, _, _ in HOUR_BUCKETS])
        if a.get("weekday") is not None:
            bucket["weekday"] = self._choice(a, "weekday", list(WEEKDAYS))
        return calc.what_if(d["rows"], s, e, self._filter(a), d["fixed"], self.ctx.tz, bucket,
                            self._num(a, "share", 0, 1), int(self._num(a, "cheaper_pct", 0, 100, 100)))

    async def _t_budget_status(self, a: dict) -> dict:
        from budget_bot.bot.control import budget_facts   # ліниво: control імпортує agent (R2)
        from budget_bot.bot.insights import cushion_facts
        d = await self._load()
        return {**budget_facts(d["snap"]), **await cushion_facts(self.ctx, self.user_id)}

    async def _t_purchase_verdict(self, a: dict) -> dict:
        from budget_bot.bot.control import verdict_facts
        grn = self._num(a, "amount_uah", 1, 100_000_000)
        snap = (await self._load())["snap"]
        return verdict_facts(purchase_verdict(snap, round(grn * 100)), snap)

    async def load_leads(self, limit: int | None = 5) -> list[Lead]:
        """Зачіпки з тих самих даних, що й інші інструменти (код рахує, агент лише перевіряє)."""
        from budget_bot.bot.insights import anomaly_rows
        d = await self._load()
        now_ts = int(self.now.timestamp())
        tz = self.ctx.tz
        async with self.ctx.session_factory() as s:
            history = await anomaly_rows(s, self.user_id, self.now)
        recent = [r for r in d["rows"] if now_ts - 30 * DAY <= r.time]
        older = [r for r in d["rows"] if now_ts - 120 * DAY <= r.time < now_ts - 30 * DAY]
        return find_leads(find_anomalies(history, self.now.date(), tz, d["fixed"]),
                          structure_shifts(recent, older, now_ts - 30 * DAY, 30, tz, d["fixed"]), d["overrides"],
                          limit=limit)

    def remember(self, value) -> None:
        """Числа, які агент отримав не через виклик інструмента (напр. зачіпки в завданні), — теж дозволені."""
        _numbers(value, self.numbers)

    async def _t_leads(self, a: dict) -> dict:
        return [lead_row(ld) for ld in await self.load_leads()]


def lead_row(ld: Lead) -> dict:
    return {"key": ld.key, "назва": ld.name, "категорія": ld.category, "група": ld.group,
            "переплата_на_місяць_грн": ld.amount // 100, **ld.facts}
