"""Набір питань для оцінки агента. ЦЕ ЧЕРНЕТКИ: власник коригує тексти й параметри під свої реальні дані.

Як додати питання: допиши рядок у QUESTIONS через один із помічників нижче.
Еталон (`expect`) рахує код через ToolBox.call, тобто ті самі інструменти, що й агент, але з фіксованими
аргументами. Агент відповів правильно, якщо кожне число еталону є в його тексті (±1%).
Місяці задано відносно --now: this_month / last_month; конкретний місяць пиши як "2026-10".
"""
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from budget_bot.agent.tools import ToolBox


@dataclass(frozen=True)
class Q:
    text: str
    expect: Callable[[ToolBox], Awaitable[list[float]]]   # ключові числа еталону


def _nums(value, key: str | None = None) -> list[float]:
    """Числа з результату інструмента: усі (key=None) або лише за ключем."""
    out: list[float] = []
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)):
        return [float(value)] if key is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            if key is None or k == key:
                out += _nums(v)
            else:
                out += _nums(v, key)
    elif isinstance(value, list):
        for v in value:
            out += _nums(v, key)
    return out


def _call(tool: str, args: dict, key: str | None = None, first: int | None = None):
    """Еталон: числа (за ключем `key`) з одного виклику інструмента; first — лише перші N чисел."""
    async def expect(box: ToolBox) -> list[float]:
        res = await box.call(tool, json.dumps(args, ensure_ascii=False))
        nums = _nums(res, key)
        return nums[:first] if first else nums
    return expect


def spent(period: str, **flt):
    return _call("spend_summary", {"period": period, **flt}, "грн")


def compare(a: str, b: str, **flt):
    return _call("compare_periods", {"period_a": a, "period_b": b, **flt}, "різниця_відсотків")


def top(by: str, period: str, n: int = 3, **flt):
    return _call("top", {"by": by, "period": period, "n": n, **flt}, "грн")


def breakdown(by: str, period: str, **flt):
    return _call("breakdown", {"by": by, "period": period, **flt}, "грн", first=3)


def _groups(res) -> list[dict]:
    items = res.get("список", []) if isinstance(res, dict) else res
    return [g for g in items if isinstance(g, dict)] if isinstance(items, list) else []


def peak(by: str, period: str, field: str = "грн", rank: str = "грн", **flt):
    """Найбільша група розбивки (за `rank`) — її `field`. breakdown за годинами/днями/чеками впорядкований
    хронологічно, тож «перші N» — це не «найбільші»."""
    async def expect(box: ToolBox) -> list[float]:
        res = await box.call("breakdown", json.dumps({"by": by, "period": period, **flt}, ensure_ascii=False))
        groups = _groups(res)
        return [float(max(groups, key=lambda g: g[rank])[field])] if groups else []
    return expect


def group(by: str, period: str, name: str, **flt):
    """Сума конкретної групи розбивки, напр. вечір «17–22»."""
    async def expect(box: ToolBox) -> list[float]:
        res = await box.call("breakdown", json.dumps({"by": by, "period": period, **flt}, ensure_ascii=False))
        return [float(g["грн"]) for g in _groups(res) if g.get("група") == name]
    return expect


def can_buy(amount: int):
    return _call("purchase_verdict", {"amount_uah": amount}, "вільно_після_покупки_грн")


QUESTIONS: list[Q] = [
    # суми за період / категорію / магазин
    Q("скільки я витратив на таксі в жовтні?", spent("2026-10", category="Таксі й транспорт")),
    Q("скільки пішло на продукти цього місяця?", spent("this_month", category="Продукти")),
    Q("скільки я витратив за останні 30 днів?", spent("last_30d")),
    Q("скільки витратив на кафе минулого місяця?", spent("last_month", category="Кафе й ресторани")),
    Q("скільки я залишив у Сільпо за 90 днів?", spent("last_90d", shop="Сільпо")),
    Q("скільки я витратив на доставку їжі цього тижня?", spent("this_week", category="Доставка їжі")),
    Q("скільки витратив на підписки за 90 днів?", spent("last_90d", category="Підписки")),
    Q("скільки було витрат минулого тижня?", spent("last_week")),
    # топи
    Q("на що пішло найбільше цього місяця?", top("category", "this_month", 1)),
    Q("топ-3 категорії за 90 днів", top("category", "last_90d", 3)),
    Q("де я найбільше ходжу по магазинах цього місяця?", top("shop", "this_month", 3)),
    Q("в яких місцях я залишив найбільше грошей за 30 днів?", top("shop", "last_30d", 3)),
    # порівняння
    Q("чи став я менше їздити на таксі ніж минулого місяця?",
      compare("last_month", "this_month", category="Таксі й транспорт")),
    Q("порівняй витрати на їжу цього місяця з минулим", compare("last_month", "this_month", category="Продукти")),
    Q("наскільки більше я витратив на кафе цього місяця ніж минулого?",
      compare("last_month", "this_month", category="Кафе й ресторани")),
    Q("мої витрати зросли чи впали проти минулого місяця?", compare("last_month", "this_month")),
    Q("чи менше я витратив цього тижня ніж минулого?", compare("last_week", "this_week")),
    # час доби / день тижня / розмір чека
    Q("у який час доби я витрачаю найбільше за 30 днів?", peak("hour", "last_30d")),
    Q("в які дні тижня я витрачаю найбільше за 90 днів?", peak("weekday", "last_90d")),
    Q("скільки я витрачаю на кафе ввечері за 90 днів?", group("hour", "last_90d", "17–22", category="Кафе й ресторани")),
    Q("які в мене чеки: дрібні чи великі, за 30 днів?", peak("amount", "last_30d", field="покупок", rank="покупок")),
    # чи можу купити
    Q("чи можу купити навушники за 3000?", can_buy(3000)),
    Q("чи можу я витратити 10000 на телефон?", can_buy(10000)),
    Q("чи можу купити кросівки за 2500?", can_buy(2500)),
    Q("чи можу дозволити собі подарунок за 1500?", can_buy(1500)),
]
