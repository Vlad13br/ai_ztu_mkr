"""💡 Порадник: код дає до 5 зачіпок, агент перевіряє їх інструментами й пише «причина → дія», код — економію.

Перевірка цифр. Відповідь агента — JSON, і загальний guard з `run_agent` бачить у ньому службові числа
(`saving_uah`, цифри в `key`). Тому guard циклу тут не вирішує: якщо він відхилив текст, беремо
відхилений JSON і перевіряємо самі, по полях:
- `cause`/`action` (те, що бачить людина) — `guard.unsupported` проти чисел з інструментів і зачіпок;
  непідтверджене число → ця порада йде шаблоном;
- `saving_uah` — має бути «економія_на_місяць_грн» з якогось виклику what_if або переплатою зачіпки
  (`lead.amount // 100`), інакше економія = `lead.amount`. what_if зараховується лише:
  з фільтром саме цієї зачіпки (категорія без магазину; магазин), за період ≥ 28 днів (коротший
  множиться до місяця й роздуває економію) і не більше, ніж витрачено за 30 днів у тому вікні.
  Для дрібниць і вихідних what_if не має такого фільтра — там завжди переплата зачіпки.
"""
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime

from budget_bot.agent.guard import numbers_in, unsupported
from budget_bot.agent.loop import AgentRun, log_run, run_agent
from budget_bot.agent.prompts import TIPS_TASK
from budget_bot.agent.tools import ToolBox, lead_row
from budget_bot.coach import SYSTEM, _clean, _scrub
from budget_bot.db import repo
from budget_bot.domain.leads import Lead

log = logging.getLogger(__name__)
MAX_LEADS = 5
MAX_ADVICE = 3
MAX_TEXT = 300
MAX_TOKENS = 1200
WHAT_IF_MONTH = "економія_на_місяць_грн"
WHAT_IF_DAYS = "днів_у_періоді"
WHAT_IF_SPENT = "грн_у_бакеті"
MIN_DAYS = 28


@dataclass(frozen=True)
class Advice:
    lead: Lead
    cause: str | None      # None → шаблон
    action: str | None
    saving: int            # коп./міс: з what_if, а якщо його немає — lead.amount


def _for_lead(args, lead: Lead) -> bool:
    """what_if рахувався саме для цієї зачіпки: та сама категорія (без магазину) чи магазин."""
    try:
        a = json.loads(args) if isinstance(args, str) else args
    except ValueError:
        return False
    if not isinstance(a, dict):
        return False
    cat, shop = a.get("category"), a.get("shop")
    if lead.target_kind == "category":
        return cat == lead.category and shop is None
    if lead.target_kind == "shop":
        if cat is not None and cat != lead.category:
            return False
        if not isinstance(shop, str) or not shop.strip():
            return False
        s, n = shop.casefold().strip(), lead.name.casefold()
        return s in n or n in s
    return False   # дрібниці / вихідні: what_if не вміє так фільтрувати → лише переплата зачіпки


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _what_if_caps(steps: list[dict], lead: Lead, value: float) -> list[int]:
    """Для кожного what_if цієї зачіпки з такою ж економією на місяць — стеля (коп.): витрати за 30 днів."""
    caps = []
    for s in steps:
        r = s.get("result")
        if s.get("tool") != "what_if" or not isinstance(r, dict):
            continue
        month, days, spent = r.get(WHAT_IF_MONTH), r.get(WHAT_IF_DAYS), r.get(WHAT_IF_SPENT)
        if not (_num(month) and _num(days) and _num(spent)) or days < MIN_DAYS:
            continue
        if float(month) == float(value) and _for_lead(s.get("args"), lead):
            caps.append(int(spent * 100 * 30 // max(days, 30)))
    return caps


def advice_saving(value, lead: Lead, steps: list[dict]) -> int:
    """Економія агента, лише якщо її порахував код: what_if на місяць саме для цієї зачіпки
    (період ≥ 28 днів, не більше витраченого) або переплата зачіпки. Інакше — переплата зачіпки."""
    if not _num(value) or value <= 0:
        return lead.amount
    if value == lead.amount // 100:
        return lead.amount
    if caps := _what_if_caps(steps, lead, value):
        return min(round(value * 100), max(caps))
    return lead.amount


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = _clean(value).strip()
    return value[:MAX_TEXT] if value else None


def _parse(text: str | None) -> dict[str, dict] | None:
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        data = json.loads(text)
    except ValueError:
        return None
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    return {r["key"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("key"), str)}


def _template(lead: Lead) -> Advice:
    return Advice(lead, None, None, lead.amount)


def _decide(leads: list[Lead], items: dict[str, dict] | None, allowed: set[float],
            steps: list[dict]) -> tuple[list[Advice], list[str]]:
    """Перші MAX_ADVICE не-noise в порядку коду; поради, що не пройшли перевірку, — шаблоном."""
    if items is None:
        return [_template(ld) for ld in leads[:MAX_ADVICE]], ["json"]
    out, notes = [], []
    for ld in leads:
        item = items.get(ld.key) or {}
        verdict = item.get("verdict")
        if verdict == "noise":
            continue
        cause, action = _text(item.get("cause")), _text(item.get("action"))
        if verdict != "real" or not cause or not action:
            out.append(_template(ld))
        elif bad := unsupported(f"{cause}\n{action}", allowed):
            notes.append(f"{ld.key}: guard " + ",".join(f"{n:g}" for n in bad))
            out.append(_template(ld))
        else:
            out.append(Advice(ld, cause, action, advice_saving(item.get("saving_uah"), ld, steps)))
        if len(out) == MAX_ADVICE:
            break
    return out, notes


async def _agent(ctx, user_id: int, now: datetime, box: ToolBox, leads: list[Lead],
                 deadline: float) -> tuple[list[Advice], bool]:
    """(поради, чи можна кешувати): збій AI (таймаут, мережа) не має закріпити шаблони на всю добу."""
    data = _scrub([lead_row(ld) for ld in leads])
    box.remember(data)
    user_text = json.dumps({"зачіпки": data}, ensure_ascii=False)
    run: AgentRun | None = None
    try:
        # "required": без жодної перевірки агент лише переказує зачіпки («виросли в 4 рази») — причини не знайде
        run = await run_agent(ctx.ai, SYSTEM, TIPS_TASK, user_text, box, deadline, max_tokens=MAX_TOKENS,
                              first_choice="required")
    except Exception:
        log.exception("advisor agent failed")
    if run is None:
        return [_template(ld) for ld in leads[:MAX_ADVICE]], False
    # guard циклу дивиться на весь JSON (службові числа) — перевіряємо по полях самі, див. docstring модуля
    text = run.text or (run.rejected if (run.error or "").startswith("guard:") else None)
    allowed = box.numbers | {abs(n) for n in box.numbers} | set(numbers_in(user_text))
    items = _parse(text)
    advices, notes = _decide(leads, items, allowed, run.steps)
    if items is not None and (run.error or "").startswith("guard:"):   # поля перевірено вище
        run.error, run.rejected, run.text = None, None, text
    if run.text is not None and notes:
        run.text += "\n[перевірка] " + "; ".join(notes)
    try:
        await log_run(ctx, user_id, "agent_tips", user_text, run, int(now.timestamp()))
    except Exception:
        log.exception("failed to write ai_log")
    return advices, not (run.error or "").startswith("ai:")


async def advise(ctx, user_id: int, now: datetime, deadline: float = 90) -> list[Advice]:
    """До 3 порад з причиною й дією (або шаблоном). Кеш на добу: /tips не чекає агента щоразу."""
    cache = getattr(ctx, "advice_cache", None)
    key = (user_id, now.date())
    if cache is not None and key in cache:
        return cache[key]
    box = ToolBox(ctx, user_id, now)
    async with ctx.session_factory() as s:
        blocked = repo.blocked_keys(await repo.opportunity_tracks(s, user_id), int(now.timestamp()))
    leads = [ld for ld in await box.load_leads(limit=None) if ld.key not in blocked][:MAX_LEADS]
    cacheable = True
    if not leads:
        advices: list[Advice] = []
    elif not ctx.ai.enabled:
        advices = [_template(ld) for ld in leads[:MAX_ADVICE]]
    else:
        advices, cacheable = await _agent(ctx, user_id, now, box, leads, deadline)
    if cache is not None and cacheable:
        for old in [k for k in cache if k[1] != now.date()]:
            del cache[old]
        cache[key] = advices
    return advices
