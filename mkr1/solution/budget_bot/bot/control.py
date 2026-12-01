import asyncio
import logging
from contextlib import suppress
from datetime import datetime, timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from budget_bot import charts
from budget_bot.bot.insights import cushion_facts, load_cushion
from budget_bot.bot.opportunities import advice_messages, verified_between, week_block
from budget_bot.bot.keyboards import INFO_BUTTON, charts_keyboard, recurring_keyboard
from budget_bot.bot.parsing import (
    is_price_question, parse_amount, parse_limit_args, parse_question_amount, parse_salary_pattern, parse_savings,
)
from budget_bot.bot.texts import (
    INTENT_LABELS, fmt_date, format_ai_log, format_analysis, format_limits, format_recurring,
    NO_TIPS, format_cushion, format_overview, format_price_range, format_today,
    format_salary_breakdown, format_verdict,
    format_weekly, group_facts, recommendation,
    split_message, verdict_label, weekly_fallback_tip,
)
from budget_bot.budget import budget_snapshot, limit_history_bounds, period_bounds, period_limits
from budget_bot.agent.guard import numbers_in
from budget_bot.agent.loop import log_run, run_agent
from budget_bot.agent.prompts import ASK_TASK
from budget_bot.agent.tools import ToolBox
from budget_bot.coach import SYSTEM, _clean, _scrub, coach_text
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.domain.analysis import build_month_analysis, previous_period
from budget_bot.domain.analytics import month_bounds, shift_month, spent_by_category
from budget_bot.domain.chart_data import (
    PaceChart, category_bars, cumulative_by_day, limit_bars, monthly_stacks,
)
from budget_bot.domain.forecast import pay_period
from budget_bot.domain.limits import is_limitable, limit_rows, limit_spent, monthly_blocks
from budget_bot.domain.money import fmt_uah, fmt_usd
from budget_bot.domain.recurring import detect_recurring, new_recurring
from budget_bot.domain.goals import Goal, evaluate_goals, goal_text, propose_goals
from budget_bot.domain.review import build_weekly, weekly_facts
from budget_bot.domain.groups import group_split
from budget_bot.domain.results import focus_items, month_results
from budget_bot.domain.verdict import price_range, purchase_verdict
from budget_bot.domain.structure import describe as describe_shift, structure_shifts

router = Router()
log = logging.getLogger(__name__)


async def today_text(ctx: AppContext, user_id: int) -> str:
    rate = await ctx.rates.get()
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        snap = await budget_snapshot(s, user, datetime.now(ctx.tz), rate)
    return format_today(snap)


@router.message(Command("today"))
async def cmd_today(message: Message, ctx: AppContext) -> None:
    await message.answer(await today_text(ctx, message.from_user.id))


async def overview_text(ctx: AppContext, user_id: int) -> str:
    rate = await ctx.rates.get()
    now = _now(ctx)
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        snap = await budget_snapshot(s, user, now, rate)
    cushion = await load_cushion(ctx, user_id, now)
    return format_overview(snap) + (f"\n\n{format_cushion(cushion)}" if cushion else "")


@router.message(Command("overview"))
async def cmd_overview(message: Message, ctx: AppContext) -> None:
    await message.answer(await overview_text(ctx, message.from_user.id))


class IncomeInput(StatesGroup):
    waiting = State()


def _parse_usd(text: str | None) -> int:
    cents = parse_amount((text or "").replace("$", ""))
    if cents <= 0:
        raise ValueError(text)
    return cents


async def _save_income(message: Message, ctx: AppContext, cents: int) -> None:
    rate = await ctx.rates.get()
    if rate is None:
        await message.answer("Не вдалося отримати курс долара від моно — спробуй за кілька хвилин.")
        return
    now = datetime.now(ctx.tz)
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        period = pay_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        await repo.set_period_income(s, user.id, period.start, cents, round(cents * rate))
        await s.commit()
    async with ctx.session_factory() as s:
        snap = await budget_snapshot(s, user, now, rate)
    await message.answer(f"✅ Зарплата за місяць з {fmt_date(period.start)}: {fmt_usd(cents)} "
                         f"≈ {fmt_uah(round(cents * rate))} (курс {rate:g})\n\n" + format_salary_breakdown(snap))


@router.message(Command("income"))
async def cmd_income(message: Message, command: CommandObject, ctx: AppContext, state: FSMContext) -> None:
    if not (command.args or "").strip():
        await state.set_state(IncomeInput.waiting)
        await message.answer("💵 Скільки твоя зарплата за цей місяць у доларах? Напиши число, напр. 1050 "
                             "(/cancel — скасувати)")
        return
    try:
        cents = _parse_usd(command.args)
    except ValueError:
        await message.answer("Формат: /income 1050 — твоя зарплата за цей місяць у доларах")
        return
    await state.clear()
    await _save_income(message, ctx, cents)


@router.message(IncomeInput.waiting, F.text, ~F.text.startswith("/"), F.text != INFO_BUTTON)
async def got_income(message: Message, ctx: AppContext, state: FSMContext) -> None:
    try:
        cents = _parse_usd(message.text)
    except ValueError:
        await message.answer("Напиши лише суму в доларах, напр. 1050 (/cancel — скасувати)")
        return
    await state.clear()
    await _save_income(message, ctx, cents)


@router.message(Command("save"))
async def cmd_save(message: Message, command: CommandObject, ctx: AppContext) -> None:
    try:
        currency, amount = parse_savings(command.args)
    except ValueError:
        await message.answer("Формат: /save 100$ або /save 5000 (грн) — скільки відкладати на місяць "
                             "(0 — вимкнути)")
        return
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        user.savings_usd = amount if currency == "usd" else 0
        user.savings_monthly = amount if currency == "uah" else 0
        await s.commit()
    shown = fmt_usd(amount) if currency == "usd" else fmt_uah(amount)
    await message.answer(f"✅ План відкладання: {shown} на місяць" if amount
                         else "✅ План відкладання вимкнено")


@router.message(Command("salary"))
async def cmd_salary(message: Message, command: CommandObject, ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        current = user.salary_pattern
        await s.commit()
    if not (command.args or "").strip():
        await message.answer(f"Зарплату впізнаю за текстом: «{escape(current or '—')}».\n"
                             "Змінити: /salary acme (частина опису надходження), очистити: /salary -")
        return
    try:
        pattern = parse_salary_pattern(command.args)
    except ValueError:
        await message.answer("Треба щонайменше 3 символи з опису зарплати, напр. /salary acme")
        return
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, message.from_user.id)
        user.salary_pattern = pattern or None
        await s.commit()
    await message.answer(f"✅ Зарплату впізнаватиму за «{escape(pattern)}»" if pattern
                         else "✅ Шаблон зарплати очищено — період рахую від /payday")


@router.message(Command("limit"))
async def cmd_limit(message: Message, command: CommandObject, ctx: AppContext) -> None:
    uid = message.from_user.id
    if command.args:
        args = command.args.strip()
        auto = args.casefold().endswith(" авто")   # повернути автоматичний = прибрати свій
        try:
            category, amount = parse_limit_args(args[:-len("авто")] + "0" if auto else args)
        except ValueError:
            await message.answer("Формат: /limit кафе 3000 · авто — повернути автоматичний · 0 — вимкнути. "
                                 "Категорію можна скоротити.")
            return
        if not is_limitable(category):
            await message.answer(f"{category} — велика чи разова категорія: місячний ліміт тут не працює, "
                                 "у /limit видно, скільки зазвичай.")
            return
        async with ctx.session_factory() as s:
            await repo.set_limit(s, uid, category, None if auto else amount)
            await s.commit()
        await message.answer(f"✅ {category}: ліміт знову автоматичний" if auto
                             else f"✅ {category}: твій ліміт {fmt_uah(amount)} на період" if amount
                             else f"🔕 {category}: ліміт вимкнено (повернути: /limit {category.split()[0].lower()} авто)")
        return

    now = datetime.now(ctx.tz)
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, uid)
        period = pay_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        start_ts, _ = period_bounds(period, ctx.tz)
        rows = await repo.tx_rows(s, uid, start_ts, int(now.timestamp()) + 1)
        blocks = monthly_blocks(await repo.tx_rows(s, uid, *limit_history_bounds(start_ts)), period.start, ctx.tz)
        limits = await period_limits(s, uid, period.start, ctx.tz)
        manual = await repo.limits_for(s, uid)
    await message.answer(format_limits(*limit_rows(limit_spent(rows), spent_by_category(rows), blocks, limits, manual)))


async def refresh_recurring(ctx: AppContext, user_id: int) -> None:
    now = datetime.now(ctx.tz)
    async with ctx.session_factory() as s:
        rows = await repo.tx_rows(s, user_id, int((now - timedelta(days=130)).timestamp()),
                                  int(now.timestamp()) + 1)
        await repo.sync_recurring(s, user_id, detect_recurring(rows, now.date(), ctx.tz))
        await s.commit()


async def recurring_view(ctx: AppContext, user_id: int):
    now = _now(ctx)
    async with ctx.session_factory() as s:
        payments = await repo.recurring_list(s, user_id)
        rows = await repo.tx_rows(s, user_id, int((now - timedelta(days=180)).timestamp()), int(now.timestamp()) + 1)
    new_ids = new_recurring(payments, rows, now.date(), ctx.tz)
    return format_recurring(payments, new_ids, now.date()), recurring_keyboard(payments)


@router.message(Command("recurring"))
async def cmd_recurring(message: Message, ctx: AppContext) -> None:
    await refresh_recurring(ctx, message.from_user.id)
    text, keyboard = await recurring_view(ctx, message.from_user.id)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("rec:"))
async def on_recurring(cb: CallbackQuery, ctx: AppContext) -> None:
    _, pid, flag = (cb.data.split(":") + ["", ""])[:3]
    async with ctx.session_factory() as s:
        if not pid.isdigit() or flag not in {"0", "1", "u"}:
            p = None
        elif flag == "u":
            p = await repo.toggle_unneeded(s, int(pid), cb.from_user.id)
        else:
            p = await repo.set_recurring(s, int(pid), cb.from_user.id, flag == "1")
        await s.commit()
    if p is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    text, keyboard = await recurring_view(ctx, cb.from_user.id)
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(text, reply_markup=keyboard)
    if flag == "u":
        await cb.answer("🚫 Позначив непотрібною — скасуй сам, коли зручно" if p.unneeded else "Добре, потрібна")
    else:
        await cb.answer("Враховую" if p.confirmed else "Добре, не враховую")


_INTENTS = {"p": "planned", "i": "impulse", "n": "needed"}


@router.callback_query(F.data.startswith("intent:"))
async def on_intent(cb: CallbackQuery, ctx: AppContext) -> None:
    tx_id, _, code = cb.data.removeprefix("intent:").rpartition(":")
    intent = _INTENTS.get(code) if tx_id else None
    async with ctx.session_factory() as s:
        tx = await repo.set_intent(s, tx_id, cb.from_user.id, intent) if intent else None
        await s.commit()
    if tx is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest, AttributeError):  # повідомлення могло бути недоступним
        await cb.message.edit_text(f"{cb.message.html_text}\n\nЗаписав: {INTENT_LABELS[intent]}")
    await cb.answer("Дякую!")


async def _typing(message: Message) -> None:
    with suppress(Exception):  # «друкує…», поки чекаємо AI; не критично
        await message.bot.send_chat_action(message.chat.id, "typing")


async def _keep_typing(message: Message, every: float = 4.0) -> None:
    while True:
        await asyncio.sleep(every)
        await _typing(message)


def budget_facts(snap, note: str = "") -> dict:
    """Спільний контекст бюджету для AI: ліміт на день, темп і явне попередження про брак грошей."""
    facts = {"можна_сьогодні_грн": snap.left_today // 100, "бюджет_на_день_грн": snap.per_day // 100,
             "днів_до_зарплати": snap.days_left,
             "вільно_до_зарплати_грн": (snap.free_pool - snap.spent_today) // 100}
    habit = getattr(snap, "habit", None)
    if habit is not None:
        # та сама модель, що в /today і /overview: звичний темп (будні/вихідні) проти безпечного ліміту
        facts["звичний_темп_на_щодень_грн"] = habit.habit_per_day // 100
        if habit.overshoot > 0:
            cut = max(0, habit.habit_per_day - habit.safe_per_day) // 100
            facts["скоротити_на_день_грн"] = cut
            facts["попередження"] = (f"У звичному темпі ({habit.habit_per_day // 100} грн/день) до зарплати "
                                     f"не вистачить ~{habit.overshoot // 100} грн" + (f", {note}" if note else "")
                                     + (f"; щоб вкластися, витрачай на {cut} грн/день менше" if cut else ""))
    elif snap.forecast.run_out is not None:
        gap = (snap.period.next_payday - snap.forecast.run_out).days
        cut = max(0, snap.forecast.pace - snap.per_day) // 100
        facts["скоротити_на_день_грн"] = cut
        facts["попередження"] = (f"На поточному темпі ({snap.forecast.pace // 100} грн/день) гроші закінчаться "
                                 f"{fmt_date(snap.forecast.run_out)} — за {gap} дн. до зарплати"
                                 + (f", {note}" if note else "")
                                 + (f"; щоб дотягнути, витрачай на {cut} грн/день менше" if cut else ""))
    return facts


async def _snapshot(ctx, user_id: int):
    rate = await ctx.rates.get()
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        return await budget_snapshot(s, user, _now(ctx), rate)


def _now(ctx) -> datetime:
    return datetime.now(ctx.tz)


def week_bounds(now: datetime) -> tuple[int, int, int]:
    """Останні 7 календарних днів до «зараз» і 7 перед ними: без дірок між розборами й з урахуванням DST."""
    return (int((now - timedelta(days=14)).timestamp()), int((now - timedelta(days=7)).timestamp()),
            int(now.timestamp()))


async def weekly_text(ctx: AppContext, user_id: int) -> str:
    now = _now(ctx)
    prev_start, week_start, end = week_bounds(now)
    now_ts = end + 1
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        period = pay_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        p_start, p_end = period_bounds(period, ctx.tz)
        week = await repo.tx_rows(s, user_id, week_start, now_ts)
        prev = await repo.tx_rows(s, user_id, prev_start, week_start)
        in_period = await repo.tx_rows(s, user_id, p_start, now_ts)
        limits = await period_limits(s, user_id, period.start, ctx.tz)
        overrides = await repo.group_overrides(s, user_id)
    progress = min(1.0, max(0.0, (now_ts - p_start) / max(1, p_end - p_start)))
    review = build_weekly(week, prev, in_period, limits, progress, tz=ctx.tz)
    split = group_split(week, overrides)
    snap = await _snapshot(ctx, user_id)
    past, goals = await _sync_goals(ctx, user_id, review, snap.days_left, end)
    facts = {**weekly_facts(review, snap.days_left), **budget_facts(snap), "групи_витрат": group_facts(split),
             **await cushion_facts(ctx, user_id)}
    if past:
        facts["минулі_цілі"] = [{"ціль": goal_text(x.goal), "факт": x.actual, "виконано": x.done} for x in past]
    if goals:
        facts["нові_цілі_на_наступний_тиждень"] = [goal_text(g) for g in goals]
    block, opp_facts = await week_block(ctx, user_id, now)
    facts.update(opp_facts)
    tip = await coach_text(ctx, user_id, "weekly", facts, weekly_fallback_tip(review))
    block = f"\n\n{block}" if block else ""
    return f"{format_weekly(review, past, goals, split)}{block}\n\n💡 {tip}"


GOAL_REUSE_SECONDS = 6 * 86_400  # ціль живе тиждень: /week посеред тижня бачить ті самі цілі, а не «закриває» їх


async def _sync_goals(ctx: AppContext, user_id: int, review, days_left: int, now_ts: int):
    """Перевіряє цілі минулого тижня й ставить нові (або повертає вже поставлені цього тижня)."""
    async with ctx.session_factory() as s:
        opened = await repo.open_goals(s, user_id)
        fresh = [g for g in opened if now_ts - g.created_at < GOAL_REUSE_SECONDS]
        past = []
        for row in (g for g in opened if g not in fresh):
            # ціль — на 7 днів від постановки, навіть якщо перевіряємо пізніше
            rows = await repo.tx_rows(s, user_id, row.created_at, min(now_ts, row.created_at + 7 * 86_400) + 1)
            [result] = evaluate_goals([Goal(row.kind, row.name, row.target, row.baseline)], rows)
            await repo.close_goal(s, row, result.actual, result.done)
            past.append(result)
        if fresh:
            goals = [Goal(g.kind, g.name, g.target, g.baseline) for g in fresh]
        else:
            goals = propose_goals(review, days_left)
            await repo.add_goals(s, user_id, now_ts, goals)
        await s.commit()
    return past, goals


@router.message(Command("week"))
async def cmd_week(message: Message, ctx: AppContext) -> None:
    await _typing(message)
    for part in split_message(await weekly_text(ctx, message.from_user.id)):
        await message.answer(part)
    png = await limits_chart(ctx, message.from_user.id)
    if png:
        await message.answer_photo(BufferedInputFile(png, "limits.png"), caption="🎯 Ліміти на цей місяць")


@router.message(Command("ask"))
async def cmd_ask(message: Message, command: CommandObject, ctx: AppContext) -> None:
    question = (command.args or "").strip()[:300]
    if not question:
        await message.answer("Напиши питання після команди, напр.: /ask чи можу я купити навушники за 3000?")
        return
    await _typing(message)
    await message.answer(await ask_reply(ctx, message.from_user.id, question, lambda: _keep_typing(message)))


async def ask_reply(ctx, user_id: int, question: str, keep_typing=None) -> str:
    """Відповідь на /ask (HTML): агент або код-шаблон. Спільна для бота й демо (budget_bot.demo)."""
    rate = await ctx.rates.get()
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        snap = await budget_snapshot(s, user, _now(ctx), rate)
    amount = parse_question_amount(question)
    fallback, extra, with_fallback = format_today(snap), set(), False
    if amount:
        v = purchase_verdict(snap, amount)
        fallback, with_fallback = format_verdict(v), True
        extra = _fact_numbers(verdict_facts(v, snap))
    elif is_price_question(question):
        p = price_range(snap)
        fallback, with_fallback = format_price_range(p), True
        extra = _fact_numbers(price_facts(p))
    extra |= set(numbers_in(fallback)) | set(numbers_in(question))   # числа з оригіналу питання
    text = await _agent_text(ctx, user.id, _scrub(question), extra, keep_typing)
    if not text:
        return fallback
    return f"{fallback}\n\n💬 {text}" if with_fallback else f"💬 {text}"


async def _agent_text(ctx, user_id: int, question: str, extra: set[float], keep_typing=None) -> str | None:
    """Відповідь агента (екрановану) або None → показати шаблон. Нічого не кидає."""
    if not ctx.ai.enabled:
        return None
    now = _now(ctx)
    run = None
    typing = asyncio.create_task(keep_typing()) if keep_typing else None
    try:
        run = await run_agent(ctx.ai, SYSTEM, ASK_TASK, question, ToolBox(ctx, user_id, now), 30,
                              extra_allowed=extra)
    except Exception:
        log.exception("agent failed")
    finally:
        if typing is not None:
            typing.cancel()
    if run is None:
        return None
    try:
        await log_run(ctx, user_id, "agent_ask", question, run, int(now.timestamp()))
    except Exception:
        log.exception("failed to write ai_log")
    return escape(_clean(run.text)) if run.text else None


def _fact_numbers(facts: dict) -> set[float]:
    out: set[float] = set()
    for value in facts.values():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            out.add(float(value))
        elif isinstance(value, str):
            out.update(numbers_in(value))
    return out


def price_facts(p) -> dict:
    facts = {"комфортна_ціна_до_грн": p.comfort // 100, "максимальна_ціна_грн": p.maximum // 100,
             "бюджет_на_день_при_максимумі_грн": p.per_day_at_max // 100}
    if p.daily_short:
        facts["на_щодень_уже_бракує_грн"] = p.daily_short // 100
    if len(p.steps) > 1:
        facts["сходинки_ціна_і_бюджет_на_день"] = "; ".join(f"{price // 100} грн → {day // 100} грн/день"
                                                          for price, day in p.steps)
    return facts


def verdict_facts(v, snap) -> dict:
    facts = {"сума_покупки_грн": v.amount // 100, "вердикт": verdict_label(v), "рекомендація": recommendation(v),
             "бюджет_на_день_після_грн": v.per_day_after // 100,
             "бюджет_на_день_зменшиться_на_грн": (v.per_day_now - v.per_day_after) // 100,
             "вкладається_сьогодні": v.amount <= snap.left_today, "вистачає_до_зарплати": v.free_after >= 0,
             "вільно_після_покупки_грн": v.free_after // 100}
    if v.overshoot_after is not None:
        facts["перевищення_у_звичному_темпі_після_грн"] = max(0, v.overshoot_after) // 100
    if v.from_savings and v.savings_pct_after is not None:
        facts["мета_відкласти_відсотків_після"] = v.savings_pct_after
    return facts


@router.message(Command("tips"))
async def cmd_tips(message: Message, ctx: AppContext) -> None:
    """Поради «причина → дія → економія»: зачіпки з коду, перевіряє агент; кожна — зі своїми кнопками."""
    await _typing(message)
    typing = asyncio.create_task(_keep_typing(message))
    try:
        messages = await advice_messages(ctx, message.from_user.id, _now(ctx))
    finally:
        typing.cancel()
    if not messages:
        await message.answer(NO_TIPS)
        return
    for text, keyboard in messages:
        await message.answer(text, reply_markup=keyboard)


@router.message(Command("ai"))
async def cmd_ai(message: Message, ctx: AppContext) -> None:
    since = int(_now(ctx).timestamp()) - 30 * 86_400
    async with ctx.session_factory() as s:
        logs = await repo.recent_ai_logs(s, message.from_user.id)
        count, cost = await repo.ai_usage_since(s, message.from_user.id, since)
    status = "увімкнено" if ctx.ai.enabled else "вимкнено (немає ключів у .env)"
    await message.answer(f"AI: {status}\n\n" + format_ai_log(logs, count, cost, ctx.tz))


async def _period_data(ctx: AppContext, user_id: int):
    now = _now(ctx)
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        period = pay_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        start_ts, end_ts = period_bounds(period, ctx.tz)
        rows = await repo.tx_rows(s, user_id, start_ts, int(now.timestamp()) + 1)
        limits = await period_limits(s, user_id, period.start, ctx.tz)
    progress = min(1.0, max(0.0, (now.timestamp() - start_ts) / max(1, end_ts - start_ts)))
    return now, period, start_ts, rows, limits, progress


async def limits_chart(ctx: AppContext, user_id: int) -> bytes | None:
    _, _, _, rows, limits, progress = await _period_data(ctx, user_id)
    return charts.render_limits(limit_bars(rows, limits), progress) if limits else None


async def chart_png(ctx: AppContext, user_id: int, kind: str) -> tuple[bytes, str]:
    now, period, start_ts, rows, limits, progress = await _period_data(ctx, user_id)
    if kind == "pace":
        snap = await _snapshot(ctx, user_id)
        async with ctx.session_factory() as s:
            fixed = await repo.fixed_descriptions(s, user_id)
        series = cumulative_by_day(rows, period.start, now.date(), ctx.tz, exclude_descriptions=fixed)
        spent = series[-1][1] if series else 0
        # межа = вже витрачене + вільне до зарплати (як у прогнозі) → перетин лінії = «гроші закінчаться»
        free = snap.free_pool - snap.spent_today   # = залишок − обовʼязкові
        pace, run_out = snap.forecast.pace, snap.forecast.run_out
        if snap.habit is not None:   # той самий звичний темп, що в /today
            pace = snap.habit.habit_per_day
            run_out = (now.date() + timedelta(days=max(0, free) // pace)
                       if snap.habit.overshoot > 0 and pace > 0 else None)
        chart = PaceChart(series, spent + free, period.start, period.next_payday, now.date(), pace, run_out)
        caption = (f"📉 Звичний темп на щодень: {fmt_uah(pace - pace % 100)}/день, безпечний ліміт "
                   f"{fmt_uah(snap.per_day - snap.per_day % 100)}/день. "
                   + (f"У звичному темпі гроші закінчаться ~{fmt_date(run_out)}." if run_out
                      else "Вкладаєшся до зарплати 👍"))
        return charts.render_pace(chart), caption
    if kind == "limits":
        return charts.render_limits(limit_bars(rows, limits), progress), "🎯 Ліміти на цей місяць"
    if kind == "cats":
        async with ctx.session_factory() as s:
            history = await repo.tx_rows(s, user_id, *limit_history_bounds(start_ts))
        oldest = min((r.time for r in history), default=start_ts)
        months = min(3.0, (start_ts - oldest) / (30 * 86_400))
        title = f"Куди пішли гроші з {fmt_date(period.start)}"
        bars = category_bars(rows, history, months, fraction=progress)
        return charts.render_categories(bars, title), f"📊 {title} (сірим — скільки зазвичай за стільки ж днів)"
    months = []
    async with ctx.session_factory() as s:
        for delta in range(-5, 1):
            y, m = shift_month(now.year, now.month, delta)
            months.append(((y, m), await repo.tx_rows(s, user_id, *month_bounds(y, m, ctx.tz))))
    return (charts.render_months(*monthly_stacks(months, partial_last=True)),
            "📈 Витрати за останні 6 місяців (* — поточний, ще неповний)")


@router.message(Command("charts"))
async def cmd_charts(message: Message) -> None:
    await message.answer("Який графік показати?", reply_markup=charts_keyboard())


@router.callback_query(F.data.startswith("chart:"))
async def on_chart(cb: CallbackQuery, ctx: AppContext) -> None:
    kind = cb.data.removeprefix("chart:")
    if kind not in {"pace", "limits", "cats", "months"}:
        await cb.answer()
        return
    await cb.answer("Малюю…")
    png, caption = await chart_png(ctx, cb.from_user.id, kind)
    await cb.message.answer_photo(BufferedInputFile(png, f"{kind}.png"), caption=caption)


async def analysis_text(ctx: AppContext, user_id: int) -> str:
    now = _now(ctx)
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        start, end = previous_period(now.date(), await repo.salary_dates(s, user, ctx.tz), user.payday)
        start_ts = int(datetime.combine(start, datetime.min.time(), ctx.tz).timestamp())
        end_ts = int(datetime.combine(end, datetime.min.time(), ctx.tz).timestamp())
        rows = await repo.tx_rows(s, user_id, start_ts, end_ts)
        history = await repo.tx_rows(s, user_id, *limit_history_bounds(start_ts))
        limits = await period_limits(s, user_id, start, ctx.tz)
        income = await repo.period_income(s, user_id, start)
        goals = await repo.goals_between(s, user_id, start_ts, end_ts)
        coach_goals = await repo.coach_goals_between(s, user_id, start_ts, end_ts)
        anomaly_keys = await repo.log_keys_between(s, user_id, "anomaly:", start_ts, end_ts)
        fixed = await repo.fixed_descriptions(s, user_id)
        overrides = await repo.group_overrides(s, user_id)
        savings = user.savings_monthly
        if user.savings_usd:
            rate = await ctx.rates.get()
            savings = round(user.savings_usd * rate) if rate else 0
    oldest = min((r.time for r in history), default=start_ts)
    months = min(3.0, (start_ts - oldest) / (30 * 86_400))
    facts = build_month_analysis(rows, history, limits, months, (start, end),
                                 income.amount_uah if income else None, savings, goals, ctx.tz, fixed=fixed)
    facts["групи_витрат"] = group_facts(group_split(rows, overrides))
    results = month_results(focus_items(coach_goals, anomaly_keys, limits), rows, history, start_ts,
                            (end - start).days)
    shifts = structure_shifts(rows, history, start_ts, (end - start).days, ctx.tz, fixed)
    verified = await verified_between(ctx, user_id, start_ts, end_ts)
    if verified:
        facts["перевірені_спроби"] = verified
    if shifts:
        facts["приховане_зростання"] = [{"опис": describe_shift(x), "за_місяць_грн": x.month_delta // 100}
                                        for x in shifts[:4]]
    if results:
        facts["результати"] = results
    facts.update(await cushion_facts(ctx, user_id))
    header = format_analysis(facts)
    story = await coach_text(ctx, user_id, "analysis", facts, "", client=getattr(ctx, "ai_strong", None),
                             max_tokens=900)
    if not story and getattr(ctx, "ai_strong", None) is not None:
        # сильна модель не встигла чи впала — краще розбір звичайною, ніж жодного
        story = await coach_text(ctx, user_id, "analysis", facts, "", max_tokens=900)
    return f"{header}\n\n🧑‍🏫 {story}" if story else header


@router.message(Command("analysis"))
async def cmd_analysis(message: Message, ctx: AppContext) -> None:
    await _typing(message)
    for part in split_message(await analysis_text(ctx, message.from_user.id)):
        await message.answer(part)
