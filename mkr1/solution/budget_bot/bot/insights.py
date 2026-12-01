"""Куди витікають гроші: відхилення, оцінка покупок, подушка, /groups."""
import logging
from contextlib import suppress
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from budget_bot.bot.keyboards import groups_keyboard, worth_keyboard
from budget_bot.bot.texts import (
    WORTH_LABELS, format_anomaly, format_groups, format_worth_question,
)
from budget_bot.budget import _day_start
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.domain.analytics import month_bounds, shift_month
from budget_bot.domain.anomalies import BASE_WINDOWS, WINDOW_DAYS, find_anomalies
from budget_bot.domain.cushion import Cushion, essential_monthly, make_cushion
from budget_bot.domain.forecast import available_funds
from budget_bot.domain.groups import GROUP_LABELS, GROUPABLE, VALUE, group_of
from budget_bot.domain.worth import ASK_WITHIN_DAYS, MAX_PER_DAY, worth_candidates

log = logging.getLogger(__name__)
router = Router()

MAX_ANOMALY_ALERTS = 2
ANOMALY_REPEAT_DAYS = 7
HISTORY_DAYS = WINDOW_DAYS * (BASE_WINDOWS + 1)


def _now(ctx: AppContext) -> datetime:
    return datetime.now(ctx.tz)


async def anomaly_rows(session, user_id: int, now: datetime):
    """Історія для пошуку відхилень: поточні 14 днів + 6 базових відрізків."""
    start = _day_start(now.date() - timedelta(days=HISTORY_DAYS - 1), now.tzinfo)
    return await repo.tx_rows(session, user_id, start, int(now.timestamp()) + 1)


CUSHION_MONTHS = 3


async def load_cushion(ctx: AppContext, user_id: int, now: datetime) -> Cushion | None:
    """Подушка: резерв у вільних банках проти медіани необхідних витрат за 3 повні місяці."""
    rate = await ctx.rates.get()
    async with ctx.session_factory() as s:
        overrides = await repo.group_overrides(s, user_id)
        recurring = await repo.confirmed_recurring(s, user_id)
        jars = await repo.jar_accounts(s, user_id)
        first = await repo.first_tx_time(s, user_id)
        months = []
        for k in range(1, CUSHION_MONTHS + 1):
            y, m = shift_month(now.year, now.month, -k)
            start, end = month_bounds(y, m, ctx.tz)
            if first is not None and start >= first:   # місяць, на початок якого даних ще не було, — неповний
                months.append(await repo.tx_rows(s, user_id, start, end))
    value_recurring = sum(p.amount for p in recurring if group_of(p.category, overrides) == VALUE)
    balances = {j.id: available_funds([(j.balance, 0, j.currency_code)], rate)[0] for j in jars}
    return make_cushion(sum(balances.values()), essential_monthly(months, overrides, value_recurring))


async def cushion_facts(ctx: AppContext, user_id: int) -> dict:
    """Подушка для AI: кожна порада має на неї зважати."""
    cushion = await load_cushion(ctx, user_id, datetime.now(ctx.tz))
    if cushion is None or cushion.months is None:
        return {}
    return {"подушка": {"резерв_грн": cushion.reserve // 100, "необхідні_на_місяць_грн": cushion.monthly_need // 100,
                        "місяців": cushion.months,
                        **({"наступна_ціль_грн": cushion.next_target // 100} if cushion.next_target else {})}}


async def send_anomaly_alerts(ctx: AppContext, user, now: datetime) -> int:
    """≤ 2 повідомлення на день; про ту саму аномалію — не частіше разу на 7 днів."""
    now_ts, today = int(now.timestamp()), now.date()
    picked = []
    async with ctx.session_factory() as s:
        fixed = await repo.fixed_descriptions(s, user.id)
        found = find_anomalies(await anomaly_rows(s, user.id, now), today, ctx.tz, fixed)
        budget = MAX_ANOMALY_ALERTS - await repo.count_logs_since(s, user.id, "anomaly:",
                                                                  _day_start(today, ctx.tz))
        for a in found:
            if len(picked) >= budget:
                break
            prefix = f"anomaly:{a.kind}:{a.name}:"
            last = await repo.last_log_at(s, user.id, prefix)
            if last is not None and now_ts - last < ANOMALY_REPEAT_DAYS * 86_400:
                continue
            if await repo.log_once(s, user.id, f"{prefix}{today}", now_ts):
                picked.append(a)
        await s.commit()   # спершу запис, потім відправка: краще пропустити, ніж надіслати двічі
    for a in picked:
        await ctx.bot.send_message(user.id, format_anomaly(a))
    return len(picked)


async def send_worth_questions(ctx: AppContext, user, now: datetime) -> int:
    now_ts = int(now.timestamp())
    async with ctx.session_factory() as s:
        fixed = await repo.fixed_descriptions(s, user.id)
        rows = await repo.tx_rows(s, user.id, now_ts - (ASK_WITHIN_DAYS + 1) * 86_400, now_ts + 1)
        asked = {k.removeprefix("worth:") for k in await repo.log_keys(s, user.id, "worth:")}
        left = MAX_PER_DAY - await repo.count_logs_since(s, user.id, "worth:", _day_start(now.date(), ctx.tz))
        picked = [tx for tx in worth_candidates(rows, asked, now_ts, fixed)[:max(0, left)]
                  if await repo.log_once(s, user.id, f"worth:{tx.id}", now_ts)]
        await s.commit()
    for tx in picked:
        await ctx.bot.send_message(user.id, format_worth_question(tx, ctx.tz), reply_markup=worth_keyboard(tx.id))
    return len(picked)


@router.callback_query(F.data.startswith("worth:"))
async def on_worth(cb: CallbackQuery, ctx: AppContext) -> None:
    tx_id, _, code = cb.data.removeprefix("worth:").rpartition(":")
    worth = {"y": "yes", "n": "no"}.get(code)
    async with ctx.session_factory() as s:
        tx = await repo.set_worth(s, tx_id, cb.from_user.id, worth) if tx_id and worth else None
        await s.commit()
    if tx is None:
        await cb.answer("Не знайдено", show_alert=True)
        return
    with suppress(TelegramBadRequest, AttributeError):  # повідомлення могло бути недоступним
        await cb.message.edit_text(f"{cb.message.html_text}\n\nЗаписав: {WORTH_LABELS[worth]}")
    await cb.answer("Дякую!")


@router.message(Command("groups"))
async def cmd_groups(message: Message, ctx: AppContext) -> None:
    async with ctx.session_factory() as s:
        overrides = await repo.group_overrides(s, message.from_user.id)
    await message.answer(format_groups(), reply_markup=groups_keyboard(overrides))


@router.callback_query(F.data.startswith("grp:"))
async def on_group(cb: CallbackQuery, ctx: AppContext) -> None:
    raw = cb.data.removeprefix("grp:")
    if not raw.isdigit() or int(raw) >= len(GROUPABLE):
        await cb.answer("Не знайдено", show_alert=True)
        return
    category = GROUPABLE[int(raw)]
    async with ctx.session_factory() as s:
        group = await repo.toggle_group(s, cb.from_user.id, category)
        await s.commit()
        overrides = await repo.group_overrides(s, cb.from_user.id)
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(format_groups(), reply_markup=groups_keyboard(overrides))
    await cb.answer(f"{category} → {GROUP_LABELS[group]}")
