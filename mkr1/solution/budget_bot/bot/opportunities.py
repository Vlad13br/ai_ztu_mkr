"""💡 Можливості: поради агента й шаблонні можливості, «Спробую / Не зараз», перевірка через 30 днів."""
from contextlib import suppress
from datetime import datetime, timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from budget_bot.agent.advisor import Advice, advise
from budget_bot.bot.keyboards import opportunity_keyboard
from budget_bot.bot.texts import format_advice, format_opportunity, format_track_status, format_verified
from budget_bot.budget import budget_snapshot
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.db.models import RecurringPayment
from budget_bot.db.repo import TRACK_DAYS, blocked_keys
from budget_bot.domain.forecast import saved_amount
from budget_bot.domain.leads import lead_opportunity
from budget_bot.domain.opportunities import (Opportunity, _uah, find_opportunities, new_payment_notes,
                                                rank)
from budget_bot.domain.recurring import new_recurring
from budget_bot.domain.tracking import SPENDING_TARGETS, baseline_spent, measure

router = Router()
DAY = 86_400
OTHERS = 2
# кеш порад гріє ранковий планувальник (90 с); якщо він порожній — інтерактивно чекаємо не довше 30 с
PLANNED_DEADLINE = 90
INTERACTIVE_DEADLINE = 30
TRY_HINT = "Цифри потенційні — натиснеш «Спробую», і через 30 днів перевірю, що вийшло насправді."


def _now(ctx: AppContext) -> datetime:
    return datetime.now(ctx.tz)


async def load_opportunities(ctx: AppContext, user_id: int, now: datetime) -> list[Opportunity]:
    """Можливості, що не є зачіпками (відкладати більше, непотрібна регулярна оплата), від найкращої.
    Зачіпки (`save`) перевіряє агент — див. `advice_messages`."""
    rate = await ctx.rates.get()
    async with ctx.session_factory() as s:
        user = await repo.get_or_create_user(s, user_id)
        snap = await budget_snapshot(s, user, now, rate)
        recurring = await repo.recurring_list(s, user_id)
    return rank(find_opportunities(habit=snap.habit, recurring=recurring))


async def load_new_notes(ctx: AppContext, user_id: int, now: datetime) -> list[str]:
    now_ts = int(now.timestamp())
    async with ctx.session_factory() as s:
        recurring = await repo.recurring_list(s, user_id)
        half_year = await repo.tx_rows(s, user_id, now_ts - 180 * DAY, now_ts + 1)
    return new_payment_notes(recurring, new_recurring(recurring, half_year, now.date(), ctx.tz))


def ai_label(target_kind: str, text: str) -> str:
    """Для AI: регулярний платіж часто має ім'я людини — його не передаємо."""
    return "переглянути регулярний платіж" if target_kind == "payment" else text


def latest_verified(tracks) -> list:
    """Остання перевірка кожної можливості — щоб повторні перевірки не множили «~X/міс»."""
    latest: dict = {}
    for t in tracks:
        if t.status == "verified" and (t.key not in latest or (t.checked_at or 0) > (latest[t.key].checked_at or 0)):
            latest[t.key] = t
    return list(latest.values())


def _advice_opportunity(a: Advice) -> Opportunity:
    label = (f"{a.lead.name}: {a.action}" if a.action
             else f"«{a.lead.name}»: повернешся до звичного — збережеш ~{_uah(a.saving)}/міс")
    return lead_opportunity(a.lead, label, a.saving)


async def warm_advice(ctx: AppContext, user, now: datetime) -> int:
    """Щоранку в планувальнику: поради на день — у кеш, щоб /tips і /week не чекали агента."""
    return len(await advise(ctx, user.id, now, deadline=PLANNED_DEADLINE))


async def _advice_items(ctx: AppContext, user_id: int, now: datetime,
                        deadline: float = INTERACTIVE_DEADLINE) -> list[tuple[Opportunity, str]]:
    """Поради (до 3, агент) і можливості-не-зачіпки (до OTHERS, шаблоном) за спаданням користі."""
    async with ctx.session_factory() as s:
        blocked = blocked_keys(await repo.opportunity_tracks(s, user_id), int(now.timestamp()))
    advices = [a for a in await advise(ctx, user_id, now, deadline=deadline) if a.lead.key not in blocked]
    others = [o for o in await load_opportunities(ctx, user_id, now) if o.key not in blocked][:OTHERS]
    items = [(_advice_opportunity(a), format_advice(a)) for a in advices]
    items += [(o, format_opportunity(o)) for o in others]
    return sorted(items, key=lambda item: -item[0].score)


async def _notes_message(ctx: AppContext, user_id: int, now: datetime) -> list[tuple[str, None]]:
    notes = await load_new_notes(ctx, user_id, now)
    return [("\n".join(escape(n) for n in notes), None)] if notes else []


async def advice_messages(ctx: AppContext, user_id: int, now: datetime,
                          deadline: float = INTERACTIVE_DEADLINE) -> list[tuple[str, InlineKeyboardMarkup | None]]:
    """Кожна порада — окремим повідомленням зі своїми кнопками і своїм рядком у opportunity_tracks.
    Нові регулярні платежі — останнім повідомленням, без кнопок (навіть якщо порад немає)."""
    messages: list[tuple[str, InlineKeyboardMarkup | None]] = []
    items = await _advice_items(ctx, user_id, now, deadline)
    if items:   # підказка — під останньою порадою
        opp, text = items[-1]
        items[-1] = (opp, f"{text}\n\n{TRY_HINT}")
    for opp, text in items:
        async with ctx.session_factory() as s:
            track = await repo.upsert_found(s, user_id, opp, int(now.timestamp()))
            await s.commit()
        messages.append((text, opportunity_keyboard(track.id)))
    return messages + await _notes_message(ctx, user_id, now)


async def send_weekly_best(ctx: AppContext, user, now: datetime) -> int:
    """Щопонеділка — поради тижня, кожна зі своїми кнопками (раз на тиждень; нема що — тиждень не «згорає»).
    Повертає кількість надісланих повідомлень."""
    if now.weekday() != 0:
        return 0
    messages = await advice_messages(ctx, user.id, now, deadline=PLANNED_DEADLINE)
    if not messages:
        return 0
    year, week, _ = now.isocalendar()
    async with ctx.session_factory() as s:
        fresh = await repo.log_once(s, user.id, f"opp-week:{year}-{week}", int(now.timestamp()))
        await s.commit()
    if not fresh:
        return 0
    for text, keyboard in messages:
        await ctx.bot.send_message(user.id, text, reply_markup=keyboard)
    return len(messages)


async def _baseline(ctx: AppContext, track, now: datetime) -> int:
    start = int(now.timestamp())
    if track.target_kind in SPENDING_TARGETS:
        async with ctx.session_factory() as s:
            history = await repo.tx_rows(s, track.user_id, start - 90 * DAY, start)
        return baseline_spent(history, start, track.target_kind, track.target_name, track.target_category, ctx.tz)
    if track.target_kind == "savings":
        async with ctx.session_factory() as s:
            return saved_amount(await repo.tx_rows(s, track.user_id, start - 30 * DAY, start))
    return 0


def _window_days(track) -> int:
    """Скільки чекати результату: місячна підписка списується раз на 28–31 день і може зсунутись — з запасом."""
    return TRACK_DAYS + 5 if track.target_kind == "payment" else TRACK_DAYS


async def verify_due(ctx: AppContext, user, now: datetime) -> int:
    """Тим, що «пробуєш» 30 днів, — фактичний результат і чесне повідомлення."""
    now_ts = int(now.timestamp())
    async with ctx.session_factory() as s:
        due = [t for t in await repo.opportunity_tracks(s, user.id)
               if t.status == "trying" and now_ts - t.started_at >= _window_days(t) * DAY]
    done = 0
    for t in due:
        async with ctx.session_factory() as s:
            after = await repo.tx_rows(s, user.id, t.started_at, t.started_at + _window_days(t) * DAY)
            payment = await s.get(RecurringPayment, t.ref) if t.target_kind == "payment" and t.ref else None
            names = payment.names() if payment is not None and payment.user_id == user.id else None
        result, note = measure(t, after, ctx.tz, names)
        async with ctx.session_factory() as s:
            track = await repo.get_track(s, t.id, user.id)
            track.status, track.result, track.checked_at = "verified", result, now_ts
            await s.commit()
        await ctx.bot.send_message(user.id, format_verified(t, result, note))
        done += 1
    return done


async def week_block(ctx: AppContext, user_id: int, now: datetime) -> tuple[str, dict]:
    """Блок для /week: поради тижня (без кнопок) + що пробуєш + перевірене."""
    items = await _advice_items(ctx, user_id, now)
    texts = [text for _, text in items] + [text for text, _ in await _notes_message(ctx, user_id, now)]
    async with ctx.session_factory() as s:
        tracks = await repo.opportunity_tracks(s, user_id)
    trying = [t for t in tracks if t.status == "trying"]
    verified = latest_verified(tracks)
    advice = ""
    if texts:
        advice = "\n\n".join(["💡 <b>Поради тижня</b>", *texts,
                               "Кнопки «Спробую / Не зараз» — у понеділковому повідомленні та в /tips."])
    parts = [p for p in (advice, format_track_status(trying, verified, ctx.tz)) if p]
    facts: dict = {}
    if items:
        best = items[0][0]
        facts["найкраща_можливість"] = ai_label(best.target_kind, best.text)
    if trying:
        facts["пробуєш"] = [ai_label(t.target_kind, t.label) for t in trying]
    good = [t.result for t in verified if (t.result or 0) > 0]
    if good:
        facts["перевірено_грн_на_місяць"] = sum(good) // 100
    return "\n\n".join(parts), facts


async def verified_between(ctx: AppContext, user_id: int, start_ts: int, end_ts: int) -> dict | None:
    async with ctx.session_factory() as s:
        tracks = [t for t in latest_verified(await repo.opportunity_tracks(s, user_id))
                  if start_ts <= (t.checked_at or 0) < end_ts]
    if not tracks:
        return None
    good = [t.result for t in tracks if (t.result or 0) > 0]
    return {"перевірено": len(tracks), "спрацювало": len(good), "грн_на_місяць": sum(good) // 100}


@router.callback_query(F.data.startswith("op:"))
async def on_opportunity(cb: CallbackQuery, ctx: AppContext) -> None:
    action, _, raw = cb.data.removeprefix("op:").partition(":")
    now = _now(ctx)
    async with ctx.session_factory() as s:
        track = await repo.get_track(s, int(raw), cb.from_user.id) if raw.isdigit() else None
    if track is None or action not in ("try", "no"):
        await cb.answer("Не знайдено", show_alert=True)
        return
    if track.status != "found":
        await cb.answer("Ти вже пробуєш 💪" if track.status == "trying" else "Уже вирішено")
        return
    baseline = await _baseline(ctx, track, now) if action == "try" else 0
    async with ctx.session_factory() as s:
        track = await repo.get_track(s, track.id, cb.from_user.id)
        track.status = "trying" if action == "try" else "dismissed"
        track.started_at, track.baseline = int(now.timestamp()), baseline
        await s.commit()
    check = (now + timedelta(days=TRACK_DAYS)).date()
    note = (f"💪 Записав: пробуєш. Перевірю результат {check:%d.%m}." if action == "try"
            else "🙅 Добре, сховаю цю можливість на 30 днів.")
    with suppress(TelegramBadRequest, AttributeError):
        await cb.message.edit_text(f"{cb.message.html_text}\n\n{note}")
    await cb.answer("Записав")
