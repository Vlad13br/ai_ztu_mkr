import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction, User
from budget_bot.ingest import ingest_item

log = logging.getLogger(__name__)

Notify = Callable[[User, Transaction], Awaitable[None]]
AfterIngest = Callable[[User, Account, Transaction], Awaitable[None]]
AfterUpdate = Callable[[User, Account, Transaction], Awaitable[None]]
OnDrift = Callable[[User], Awaitable[None]]


async def handle_webhook_event(
    session_factory: async_sessionmaker[AsyncSession],
    notify: Notify,
    secret: str,
    account_id: str,
    item: dict,
    after_ingest: AfterIngest | None = None,
    after_update: AfterUpdate | None = None,
    on_balance_drift: OnDrift | None = None,
) -> None:
    async with session_factory() as session:
        user = await repo.user_by_secret(session, secret)
        account = await session.get(Account, account_id)
        if user is None or account is None or account.user_id != user.id or not account.tracked:
            return
        before = await session.get(Transaction, item.get("id"))
        previous = before.amount if before is not None else None
        tx, created = await ingest_item(session, account, item)
        drift = False
        # події обробляються паралельно — старіша не має затерти новіший баланс
        if account.balance_at is None or tx.time >= account.balance_at:
            # баланс моно включає кредитний ліміт: «не сходиться» = банк змінив ліміт без транзакції
            drift = created and account.balance_at is not None and tx.balance - tx.amount != account.balance
            account.balance, account.balance_at = tx.balance, tx.time
        await session.commit()
    if drift and on_balance_drift is not None:
        await on_balance_drift(user)
    if not created:
        # «в обробці» → остаточна сума більша: ліміт міг перетнутися саме зараз
        if after_update is not None and previous is not None and tx.amount < previous:
            await after_update(user, account, tx)
        return
    if account.currency_code == 980 and tx.amount < 0 and not tx.excluded:
        try:
            await notify(user, tx)
        except Exception:
            log.exception("transaction notification failed for user %s", user.id)
    if after_ingest is not None:
        await after_ingest(user, account, tx)
