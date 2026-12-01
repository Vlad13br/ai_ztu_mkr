import json
import secrets
import time
from statistics import median
from datetime import date, datetime, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from budget_bot.db.models import (
    AiLog, Account, CategoryGroup, CategoryRule, CoachGoal, Limit, NotificationLog, OpportunityTrack, PeriodIncome,
    PeriodLimitSet,
    PlannedPurchase, RecurringPayment, Transaction, User,
)
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.categories import INCOME, INSTALLMENT, Rule, TxText, categorize, is_excluded, matched_rule
from budget_bot.domain.groups import NEED, VALUE, default_group, group_of
from budget_bot.domain.recurring import RecurringCandidate


SALARY_LOOKBACK_DAYS = 200  # досить для медіани інтервалу за ~6 зарплат


async def get_or_create_user(session: AsyncSession, telegram_id: int) -> User:
    user = await session.get(User, telegram_id)
    if user is None:
        user = User(id=telegram_id, webhook_secret=secrets.token_urlsafe(32))
        session.add(user)
        await session.flush()
    return user


async def save_mono_connection(session: AsyncSession, user: User, token_enc: str, client_id: str) -> None:
    user.mono_token_enc = token_enc
    user.mono_client_id = client_id
    await session.flush()


async def upsert_accounts(session: AsyncSession, user_id: int, client_info: dict) -> list[Account]:
    result: list[Account] = []
    for a in client_info.get("accounts", []):
        acc = await session.get(Account, a["id"])
        if acc is None:
            acc = Account(id=a["id"], user_id=user_id, kind="card",
                          tracked=a.get("currencyCode") == 980 and a.get("type") != "fop")
            session.add(acc)
        pan = (a.get("maskedPan") or ["????"])[0][-4:]
        acc.type = a.get("type")
        acc.title = f"{a.get('type', 'card')} *{pan}"
        acc.currency_code = a.get("currencyCode", 980)
        acc.balance = a.get("balance", 0)
        acc.balance_at = int(time.time())
        acc.credit_limit = a.get("creditLimit", 0)
        result.append(acc)
    for j in client_info.get("jars", []):
        acc = await session.get(Account, j["id"])
        if acc is None:
            acc = Account(id=j["id"], user_id=user_id, kind="jar", tracked=False)
            session.add(acc)
        acc.type = None
        acc.title = j.get("title") or "Банка"
        acc.currency_code = j.get("currencyCode", 980)
        acc.balance = j.get("balance", 0)
        acc.credit_limit = 0
        acc.goal = j.get("goal")
        result.append(acc)
    await session.flush()
    return result


async def toggle_tracked(session: AsyncSession, account_id: str, user_id: int) -> Account | None:
    acc = await session.get(Account, account_id)
    if acc is not None and acc.user_id != user_id:
        return None
    if acc is not None:
        acc.tracked = not acc.tracked
        await session.flush()
    return acc


async def all_accounts(session: AsyncSession, user_id: int) -> list[Account]:
    return list(await session.scalars(select(Account).where(Account.user_id == user_id)))


async def tracked_accounts(session: AsyncSession, user_id: int) -> list[Account]:
    rows = await session.scalars(
        select(Account).where(Account.user_id == user_id, Account.kind == "card", Account.tracked.is_(True))
    )
    return list(rows)


async def jar_titles(session: AsyncSession, user_id: int) -> list[str]:
    rows = await session.scalars(select(Account.title).where(Account.user_id == user_id, Account.kind == "jar"))
    return list(rows)


async def jar_accounts(session: AsyncSession, user_id: int) -> list[Account]:
    rows = await session.scalars(select(Account).where(Account.user_id == user_id, Account.kind == "jar"))
    return list(rows)


async def user_rules(session: AsyncSession, user_id: int) -> list[Rule]:
    rows = await session.scalars(
        select(CategoryRule).where(CategoryRule.user_id == user_id).order_by(CategoryRule.id.desc())
    )
    return [Rule(r.field, r.pattern, r.category) for r in rows]


async def add_rule(session: AsyncSession, user_id: int, field: str, pattern: str, category: str) -> None:
    if not pattern.strip():
        raise ValueError("empty rule pattern")
    session.add(CategoryRule(user_id=user_id, field=field, pattern=pattern.lower(), category=category))
    await session.flush()


async def apply_rule_to_past(session: AsyncSession, user_id: int, field: str, pattern: str, category: str) -> int:
    if not pattern.strip():
        raise ValueError("empty rule pattern")
    pattern = pattern.lower()
    rows = await session.scalars(
        select(Transaction).join(Account).where(Account.user_id == user_id)
    )
    count = 0
    for tx in rows:
        value = (getattr(tx, field) or "").lower()
        if tx.mark == "manual" or (category == INCOME and tx.amount < 0):
            continue   # вибране вручну не перезаписуємо; «дохід» — лише для надходжень
        if pattern in value:
            tx.category = category
            tx.mark = tx.mark or "rule"
            tx.excluded = is_excluded(category)
            count += 1
    await session.flush()
    return count


async def set_tx_category(session: AsyncSession, tx_id: str, category: str,
                          user_id: int | None = None) -> Transaction | None:
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return None
    account = await session.get(Account, tx.account_id)
    if user_id is not None and (account is None or account.user_id != user_id):
        return None
    tx.category = category
    tx.excluded = is_excluded(category)
    tx.mark = "manual"
    await session.flush()
    if account is not None:
        # оплату регулярного платежу банк міг підписати інакше — після ручної категорії підхоплюємо назву
        await adopt_recurring_alias(session, account.user_id, tx)
    return tx


async def recategorize_all(session: AsyncSession, user_id: int) -> int:
    """Перераховує категорії історії за поточними правилами; ручні зміни не чіпає."""
    rules = await user_rules(session, user_id)
    jars = await jar_titles(session, user_id)
    rows = await session.scalars(
        select(Transaction).join(Account).where(Account.user_id == user_id)
    )
    count = 0
    for tx in rows:
        if tx.mark == "manual":
            continue
        text = TxText(amount=tx.amount, mcc=tx.mcc, original_mcc=tx.original_mcc,
                      description=tx.description, counter_name=tx.counter_name, comment=tx.comment)
        category = categorize(text, rules, jars)
        tx.mark = "rule" if matched_rule(text, rules) else None
        if category != tx.category:
            tx.category = category
            tx.excluded = is_excluded(category)
            count += 1
    await session.flush()
    return count


async def user_by_secret(session: AsyncSession, secret: str) -> User | None:
    return await session.scalar(select(User).where(User.webhook_secret == secret))


async def connected_users(session: AsyncSession) -> list[User]:
    return list(await session.scalars(select(User).where(User.mono_token_enc.is_not(None))))


async def first_tx_time(session: AsyncSession, user_id: int) -> int | None:
    return await session.scalar(select(func.min(Transaction.time)).join(Account).where(Account.user_id == user_id))


async def tx_rows(session: AsyncSession, user_id: int, start_ts: int, end_ts: int) -> list[TxRow]:
    rows = await session.scalars(
        select(Transaction).join(Account).where(
            Account.user_id == user_id, Account.kind == "card",
            Account.tracked.is_(True), Account.currency_code == 980,  # валютні рахунки — пізніше (spec §5.6)
            Transaction.time >= start_ts, Transaction.time < end_ts,
        )
    )
    planned = await _planned_tx_ids(session, user_id)
    return [TxRow(t.time, t.amount, t.category, t.description, t.cashback, t.intent, t.id, t.mcc, t.id in planned,
                  t.worth) for t in rows]


async def _planned_tx_ids(session: AsyncSession, user_id: int) -> set[str]:
    return set(await session.scalars(select(PlannedPurchase.tx_id).where(
        PlannedPurchase.user_id == user_id, PlannedPurchase.tx_id.is_not(None))))


async def salary_dates(session: AsyncSession, user: User, tz: tzinfo) -> list[date]:
    pattern = (user.salary_pattern or "").strip().lower()
    if not pattern:
        return []
    rows = await session.scalars(
        select(Transaction).join(Account).where(
            Account.user_id == user.id, Transaction.amount > 0,
            Transaction.time >= int(time.time()) - SALARY_LOOKBACK_DAYS * 86_400,
        )
    )
    hits = [t for t in rows
            if pattern in (t.description or "").lower() or pattern in (t.counter_name or "").lower()]
    if not hits:
        return []
    # дрібні надходження від того ж відправника (компенсації) — не зарплата
    floor = median(t.amount for t in hits) * 0.5
    return sorted({datetime.fromtimestamp(t.time, tz).date() for t in hits if t.amount >= floor})


async def set_limit(session: AsyncSession, user_id: int, category: str, amount: int | None) -> None:
    """amount None — повернути автоматичний; 0 — ліміт вимкнено; інакше — свій ліміт."""
    existing = await session.get(Limit, (user_id, category))
    if amount is None:
        if existing is not None:
            await session.delete(existing)
    elif existing is None:
        session.add(Limit(user_id=user_id, category=category, amount=amount))
    else:
        existing.amount = amount
    await session.flush()


async def limits_for(session: AsyncSession, user_id: int) -> dict[str, int]:
    rows = await session.scalars(select(Limit).where(Limit.user_id == user_id))
    return {r.category: r.amount for r in rows}


async def period_limit_set(session: AsyncSession, user_id: int, period_start: date) -> dict[str, int] | None:
    row = await session.get(PeriodLimitSet, (user_id, period_start.isoformat()))
    return None if row is None else json.loads(row.limits)


async def save_period_limit_set(session: AsyncSession, user_id: int, period_start: date,
                                limits: dict[str, int]) -> dict[str, int]:
    """Зберегти автоліміти періоду; хтось уже зберіг паралельно — повертаємо те, що збережено першим."""
    await session.execute(insert(PeriodLimitSet).values(
        user_id=user_id, period_start=period_start.isoformat(), limits=json.dumps(limits, ensure_ascii=False))
        .on_conflict_do_nothing(index_elements=["user_id", "period_start"]))
    return await period_limit_set(session, user_id, period_start) or limits


async def log_once(session: AsyncSession, user_id: int, key: str, now_ts: int) -> bool:
    # паралельні вебхуки можуть писати той самий ключ — конфлікт = «вже надіслано»
    result = await session.execute(
        insert(NotificationLog).values(user_id=user_id, key=key, sent_at=now_ts)
        .on_conflict_do_nothing(index_elements=["user_id", "key"])
    )
    return result.rowcount == 1


async def sync_recurring(session: AsyncSession, user_id: int, candidates: list[RecurringCandidate]) -> None:
    existing = {p.description: p for p in await recurring_list(session, user_id)}
    for c in candidates:
        p = existing.get(c.description)
        if p is None:
            session.add(RecurringPayment(user_id=user_id, description=c.description, category=c.category,
                                         amount=c.amount, day=c.day, confirmed=None))
        elif p.total_payments is None:   # у розстрочки з терміном графік задав користувач — не зсуваємо
            p.amount, p.day, p.category = c.amount, c.day, c.category
    await session.flush()


async def recurring_list(session: AsyncSession, user_id: int) -> list[RecurringPayment]:
    return list(await session.scalars(
        select(RecurringPayment).where(RecurringPayment.user_id == user_id).order_by(RecurringPayment.day)
    ))


async def confirmed_recurring(session: AsyncSession, user_id: int) -> list[RecurringPayment]:
    return [p for p in await recurring_list(session, user_id) if p.confirmed]


async def fixed_descriptions(session: AsyncSession, user_id: int) -> set[str]:
    """Усі назви підтверджених регулярних платежів — моно інколи підписує той самий платіж по-різному."""
    return {n for p in await confirmed_recurring(session, user_id) for n in p.names()}


ALIAS_AMOUNT_TOLERANCE = 0.05   # та сама сума ±5%
ALIAS_DAY_WINDOW = 7            # і приблизно той самий день місяця
ALIAS_CYCLE_DAYS = 25           # старою назвою за цей час не платили — отже, назва змінилась
KYIV = ZoneInfo("Europe/Kyiv")


async def adopt_recurring_alias(session: AsyncSession, user_id: int, tx: Transaction,
                                tz: tzinfo | None = None) -> RecurringPayment | None:
    """Банк підписав регулярний платіж інакше («Андрій» → «Andrii L.»): та сама категорія, сума й день —
    запамʼятовуємо нову назву, щоб платіж не рахувався двічі."""
    if tx.amount >= 0 or tx.excluded:
        return None
    payments = await confirmed_recurring(session, user_id)
    if any(tx.description in p.names() for p in payments):
        return None
    day = datetime.fromtimestamp(tx.time, tz or KYIV).day
    for p in payments:
        gap = abs(day - p.day)
        if not (p.category == tx.category and abs(-tx.amount - p.amount) <= p.amount * ALIAS_AMOUNT_TOLERANCE
                and min(gap, 31 - gap) <= ALIAS_DAY_WINDOW):
            continue
        # платіж під старою назвою вже був цього циклу — тоді це інша оплата (Spotify ≠ Netflix), а не перейменування
        already = await session.scalar(select(func.count()).select_from(Transaction).join(Account).where(
            Account.user_id == user_id, Transaction.description.in_(p.names()), Transaction.amount < 0,
            Transaction.time >= tx.time - ALIAS_CYCLE_DAYS * 86_400, Transaction.id != tx.id))
        if not already:
            p.aliases = "\n".join(filter(None, [p.aliases, tx.description]))
            await session.flush()
            return p
    return None


async def toggle_unneeded(session: AsyncSession, payment_id: int, user_id: int) -> RecurringPayment | None:
    p = await session.get(RecurringPayment, payment_id)
    if p is None or p.user_id != user_id:
        return None
    p.unneeded = not p.unneeded
    await session.flush()
    return p


async def set_recurring(session: AsyncSession, payment_id: int, user_id: int,
                        confirmed: bool) -> RecurringPayment | None:
    p = await session.get(RecurringPayment, payment_id)
    if p is None or p.user_id != user_id:
        return None
    p.confirmed = confirmed
    await session.flush()
    return p


async def payment_named(session: AsyncSession, user_id: int, description: str) -> RecurringPayment | None:
    """Регулярний платіж, серед назв якого є ця (вкл. відхилені — розстрочку можна підтвердити терміном)."""
    return next((p for p in await recurring_list(session, user_id) if description in p.names()), None)


async def set_installment_term(session: AsyncSession, user_id: int, tx: Transaction, total: int,
                               tz: tzinfo | None = None) -> RecurringPayment:
    """Цей платіж — перший із `total` (0 — без терміну): щомісяця того ж дня, тієї ж суми."""
    first = datetime.fromtimestamp(tx.time, tz or KYIV).date()
    p = await payment_named(session, user_id, tx.description)
    if p is None:
        p = RecurringPayment(user_id=user_id, description=tx.description)
        session.add(p)
    p.category, p.amount, p.day, p.confirmed, p.unneeded = INSTALLMENT, -tx.amount, first.day, True, False
    p.first_due, p.total_payments = (first.isoformat() if total else None), total
    await session.flush()
    return p


async def set_remaining_term(session: AsyncSession, payment_id: int, user_id: int,
                             remaining: int, first: date) -> RecurringPayment | None:
    """Термін для вже відомої розстрочки: `remaining` платежів, перший — `first` (0 — без терміну)."""
    p = await session.get(RecurringPayment, payment_id)
    if p is None or p.user_id != user_id:
        return None
    p.first_due, p.total_payments = (first.isoformat() if remaining else None), remaining
    if remaining:
        p.day = first.day
    await session.flush()
    return p


async def set_period_income(session: AsyncSession, user_id: int, period_start: date,
                            amount_usd: int, amount_uah: int) -> None:
    key = (user_id, period_start.isoformat())
    income = await session.get(PeriodIncome, key)
    if income is None:
        session.add(PeriodIncome(user_id=user_id, period_start=key[1],
                                 amount_usd=amount_usd, amount_uah=amount_uah))
    else:
        income.amount_usd, income.amount_uah = amount_usd, amount_uah
    await session.flush()


async def period_income(session: AsyncSession, user_id: int, period_start: date) -> PeriodIncome | None:
    return await session.get(PeriodIncome, (user_id, period_start.isoformat()))


async def set_intent(session: AsyncSession, tx_id: str, user_id: int, intent: str) -> Transaction | None:
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return None
    account = await session.get(Account, tx.account_id)
    if account is None or account.user_id != user_id:
        return None
    tx.intent = intent
    await session.flush()
    return tx


async def group_overrides(session: AsyncSession, user_id: int) -> dict[str, str]:
    rows = await session.scalars(select(CategoryGroup).where(CategoryGroup.user_id == user_id))
    return {g.category: g.grp for g in rows}


async def toggle_group(session: AsyncSession, user_id: int, category: str) -> str:
    """Перемикає необхідне ↔ важливе; повернення до типової групи прибирає рядок."""
    row = await session.scalar(select(CategoryGroup).where(
        CategoryGroup.user_id == user_id, CategoryGroup.category == category))
    new = VALUE if group_of(category, {category: row.grp} if row else {}) == NEED else NEED
    if new == default_group(category):
        if row is not None:
            await session.delete(row)
    elif row is None:
        session.add(CategoryGroup(user_id=user_id, category=category, grp=new))
    else:
        row.grp = new
    await session.flush()
    return new


TRACK_DAYS = 30   # перевірка «спробую» і пауза після «не зараз» / перевірки


async def opportunity_tracks(session: AsyncSession, user_id: int) -> list[OpportunityTrack]:
    return list(await session.scalars(select(OpportunityTrack).where(OpportunityTrack.user_id == user_id)
                                      .order_by(OpportunityTrack.id)))


async def get_track(session: AsyncSession, track_id: int, user_id: int) -> OpportunityTrack | None:
    track = await session.get(OpportunityTrack, track_id)
    return track if track is not None and track.user_id == user_id else None


def blocked_keys(tracks, now_ts: int) -> set[str]:
    """Що не пропонувати: уже пробуєш; «не зараз» чи перевірене — молодше за 30 днів."""
    pause = TRACK_DAYS * 86_400
    return {t.key for t in tracks
            if t.status == "trying"
            or (t.status == "dismissed" and now_ts - (t.started_at or 0) < pause)
            or (t.status == "verified" and now_ts - (t.checked_at or 0) < pause)}


async def upsert_found(session: AsyncSession, user_id: int, opp, now_ts: int) -> OpportunityTrack:
    track = await session.scalar(select(OpportunityTrack).where(
        OpportunityTrack.user_id == user_id, OpportunityTrack.key == opp.key, OpportunityTrack.status == "found"))
    if track is None:
        track = OpportunityTrack(user_id=user_id, key=opp.key, status="found", created_at=now_ts, baseline=0)
        session.add(track)
    track.kind, track.text, track.effort, track.expected = opp.kind, opp.text, opp.effort, opp.amount
    track.target_kind, track.target_name = opp.target_kind, opp.target_name
    track.target_category, track.ref = opp.target_category, opp.ref
    await session.flush()
    return track


async def set_worth(session: AsyncSession, tx_id: str, user_id: int, worth: str) -> Transaction | None:
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return None
    account = await session.get(Account, tx.account_id)
    if account is None or account.user_id != user_id:
        return None
    tx.worth = worth
    await session.flush()
    return tx


async def log_keys(session: AsyncSession, user_id: int, prefix: str) -> set[str]:
    return set(await session.scalars(select(NotificationLog.key).where(
        NotificationLog.user_id == user_id, NotificationLog.key.startswith(prefix))))


async def last_log_at(session: AsyncSession, user_id: int, prefix: str) -> int | None:
    return await session.scalar(select(func.max(NotificationLog.sent_at)).where(
        NotificationLog.user_id == user_id, NotificationLog.key.startswith(prefix)))


async def count_logs_since(session: AsyncSession, user_id: int, prefix: str, since_ts: int) -> int:
    return await session.scalar(select(func.count()).select_from(NotificationLog).where(
        NotificationLog.user_id == user_id, NotificationLog.key.startswith(prefix),
        NotificationLog.sent_at >= since_ts)) or 0


async def count_logs(session: AsyncSession, user_id: int, prefix: str) -> int:
    return await session.scalar(select(func.count()).select_from(NotificationLog).where(
        NotificationLog.user_id == user_id, NotificationLog.key.startswith(prefix))) or 0


async def add_ai_log(session: AsyncSession, **fields) -> None:
    session.add(AiLog(**fields))
    await session.flush()


async def recent_ai_logs(session: AsyncSession, user_id: int, limit: int = 5) -> list[AiLog]:
    return list(await session.scalars(
        select(AiLog).where(AiLog.user_id == user_id).order_by(AiLog.created_at.desc(), AiLog.id.desc())
        .limit(limit)))


async def ai_usage_since(session: AsyncSession, user_id: int, ts: int) -> tuple[int, int]:
    rows = list(await session.scalars(select(AiLog).where(AiLog.user_id == user_id, AiLog.created_at >= ts)))
    return len(rows), sum(r.cost_micro_usd for r in rows)


async def first_tx_time(session: AsyncSession, user_id: int) -> int | None:
    return await session.scalar(select(func.min(Transaction.time)).join(Account).where(
        Account.user_id == user_id, Account.kind == "card", Account.tracked.is_(True)))


async def add_goals(session: AsyncSession, user_id: int, created_at: int, goals) -> None:
    for g in goals:
        session.add(CoachGoal(user_id=user_id, created_at=created_at, kind=g.kind, name=g.name,
                              target=g.target, baseline=g.baseline))
    await session.flush()


async def open_goals(session: AsyncSession, user_id: int) -> list[CoachGoal]:
    return list(await session.scalars(select(CoachGoal).where(
        CoachGoal.user_id == user_id, CoachGoal.done.is_(None)).order_by(CoachGoal.id)))


async def coach_goals_between(session: AsyncSession, user_id: int, start_ts: int,
                              end_ts: int) -> list[tuple[str, str]]:
    rows = await session.scalars(select(CoachGoal).where(
        CoachGoal.user_id == user_id, CoachGoal.created_at >= start_ts, CoachGoal.created_at < end_ts))
    return [(g.kind, g.name) for g in rows]


async def log_keys_between(session: AsyncSession, user_id: int, prefix: str, start_ts: int, end_ts: int) -> list[str]:
    return list(await session.scalars(select(NotificationLog.key).where(
        NotificationLog.user_id == user_id, NotificationLog.key.startswith(prefix),
        NotificationLog.sent_at >= start_ts, NotificationLog.sent_at < end_ts)))


async def close_goal(session: AsyncSession, goal: CoachGoal, actual: int, done: bool) -> None:
    goal.actual, goal.done = actual, done
    await session.flush()


async def goals_between(session: AsyncSession, user_id: int, start_ts: int, end_ts: int) -> tuple[int, int]:
    rows = list(await session.scalars(select(CoachGoal).where(
        CoachGoal.user_id == user_id, CoachGoal.created_at >= start_ts, CoachGoal.created_at < end_ts,
        CoachGoal.done.is_not(None))))
    return len(rows), sum(1 for g in rows if g.done)
