"""🔎 Зачіпки для порад: де витрати зросли проти звичного. Код лише шукає й рахує, чому — з'ясовує агент.
Фіксовані платежі (розстрочка, комуналка, податки) зачіпками не стають."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from budget_bot.domain.anomalies import shop_key
from budget_bot.domain.categories import INSTALLMENT, TAXES, UTILITIES
from budget_bot.domain.groups import VALUE, group_of
from budget_bot.domain.opportunities import EFFORT_WEIGHTS, Opportunity, _shift_target

FIXED_CATEGORIES = frozenset({INSTALLMENT, UTILITIES, TAXES})
LEAD_EFFORT = 3


@dataclass(frozen=True)
class Lead:
    key: str              # як у find_opportunities: "save:shop:<cat>:<shop_key>" | "save:<target_kind>:<name>"
    target_kind: str      # category | shop | small | weekend
    name: str
    category: str | None
    group: str            # "need" | "value"
    amount: int           # коп./міс — потенційна переплата
    effort: int
    facts: dict = field(default_factory=dict, compare=False)

    @property
    def score(self) -> float:
        return self.amount / EFFORT_WEIGHTS[self.effort]


def _grn(kop: int) -> int:
    return round(kop / 100)


def _anomaly_facts(a) -> dict:
    return {"за_14_днів_грн": _grn(a.current), "звично_грн": _grn(a.usual),
            "зростання_відсотків": a.growth_pct, "покупок": a.count}


def _shift_facts(s) -> dict:
    usual = round(s.count_usual)
    if s.kind == "check":
        change = f"середній чек {_grn(s.check_now)} грн замість звичних {_grn(s.check_usual)} грн"
    elif s.kind == "count":
        change = f"{s.count_now} покупок замість звичних {usual}"
    elif s.kind == "small":
        change = f"дрібних покупок {s.count_now} замість звичних {usual}"
    else:
        change = "частка витрат у вихідні зросла"
    return {"покупок": s.count_now, "як_змінилось": change}


def find_leads(anomalies: Sequence, shifts: Sequence, overrides: Mapping[str, str],
               limit: int | None = 5) -> list[Lead]:
    candidates = [(a.name, a.month_extra, a.kind, a.category, _anomaly_facts(a)) for a in anomalies]
    for s in shifts:
        candidates.append((s.name, s.month_delta, *_shift_target(s), _shift_facts(s)))
    candidates = [c for c in candidates if c[3] not in FIXED_CATEGORIES]
    whole = {c[3] for c in candidates if c[2] == "category"}
    found: dict[str, Lead] = {}
    for name, amount, target_kind, category, facts in candidates:
        if target_kind == "shop" and category in whole:
            continue   # те саме перевищення вже є на рівні категорії — не рахуємо двічі
        key = f"save:shop:{category}:{shop_key(name)}" if target_kind == "shop" else f"save:{target_kind}:{name}"
        if key not in found or found[key].amount < amount:
            group = group_of(category, overrides) if category else VALUE
            found[key] = Lead(key, target_kind, name, category, group, amount, LEAD_EFFORT, facts)
    return sorted(found.values(), key=lambda l: -l.score)[:limit]


def lead_opportunity(lead: Lead, text: str, amount: int) -> Opportunity:
    return Opportunity("save", lead.key, text, amount, lead.effort, lead.target_kind, lead.name, lead.category)
