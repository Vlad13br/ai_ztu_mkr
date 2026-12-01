"""💡 Можливості: не проблеми, а шанси покращити фінанси — звичайні правила, AI лише пояснює.
Кожна має потенційну користь і зусилля; найкраща — користь ÷ зусилля."""
from collections.abc import Sequence
from dataclasses import dataclass

from budget_bot.domain.money import fmt_uah
from budget_bot.domain.recurring import is_fixed_payment

SURPLUS_MIN = 200_000      # запас до зарплати ≥ 2 000 грн — можна відкладати більше
ROUND = 10_000             # суми порад — до 100 грн
EFFORT_LABELS = {1: "мінімальні", 2: "низькі", 3: "середні"}
EFFORT_WEIGHTS = {1: 1.0, 2: 1.5, 3: 2.5}


@dataclass(frozen=True)
class Opportunity:
    kind: str                 # raise_savings | recurring | save
    key: str                  # стабільний: за ним статуси «пробую / не зараз»
    text: str
    amount: int               # потенційно коп./міс
    effort: int = 3
    target_kind: str = ""     # category | shop | small | weekend | payment | savings — що перевіряти
    target_name: str = ""
    target_category: str | None = None
    ref: int | None = None    # id платежу

    @property
    def score(self) -> float:
        return self.amount / EFFORT_WEIGHTS[self.effort]


def rank(opps: Sequence[Opportunity]) -> list[Opportunity]:
    return sorted(opps, key=lambda o: -o.score)


def _uah(kop: int) -> str:
    return fmt_uah(kop - kop % 100)


def _shift_target(s) -> tuple[str, str | None]:
    if s.kind in ("small", "weekend"):
        return s.kind, None
    return ("category" if s.name == s.category else "shop"), s.category


def new_payment_notes(recurring: Sequence, new_ids: set[int]) -> list[str]:
    """Нові регулярні платежі — лише нагадка їх позначити, не порада економити."""
    return [f"🆕 Новий регулярний платіж «{p.description}» (~{_uah(p.amount)}/міс) — познач у /recurring"
            for p in recurring if p.id in new_ids and p.confirmed is not False]


def find_opportunities(*, habit=None, recurring: Sequence = ()) -> list[Opportunity]:
    """raise_savings і recurring; `save` будує domain.leads (зачіпки)."""
    found: list[Opportunity] = []

    if habit is not None and -habit.overshoot >= SURPLUS_MIN:
        surplus = -habit.overshoot
        more = surplus // 2 // ROUND * ROUND
        found.append(Opportunity("raise_savings", "raise_savings",
                                 f"У звичному темпі до зарплати лишиться ~{_uah(surplus)} — можна відкладати більше: "
                                 f"+{_uah(more)}/міс (/save)", more, 2, "savings"))

    for p in recurring:
        if p.confirmed is False or not p.unneeded or is_fixed_payment(p):
            continue
        found.append(Opportunity("recurring", f"recurring:{p.id}",
                                 f"Скасуй «{p.description}» (~{_uah(p.amount)}/міс) — ти позначив її непотрібною",
                                 p.amount, 1, "payment", p.description, ref=p.id))

    return rank(found)
