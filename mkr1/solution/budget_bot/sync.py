from collections.abc import Awaitable, Callable

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction
from budget_bot.ingest import ingest_item
from budget_bot.mono.client import WINDOW, split_windows

ProgressCb = Callable[[int, int], Awaitable[None]]
BACKFILL_OVERLAP = 3600  # перекриття, щоб підхопити оновлені hold-транзакції


async def import_history(
    session_factory: async_sessionmaker[AsyncSession],
    client,
    account_ids: list[str],
    from_ts: int,
    to_ts: int,
    on_progress: ProgressCb | None = None,
) -> int:
    windows = split_windows(from_ts, to_ts)
    total = len(windows) * len(account_ids)
    done = 0
    created_count = 0
    for account_id in account_ids:
        for start, end in windows:
            items = await client.statement_window(account_id, start, end)
            async with session_factory() as session:
                account = await session.get(Account, account_id)
                for item in items:
                    _, created = await ingest_item(session, account, item)
                    created_count += created
                # hold, якого більше немає у виписці, банк скасував
                await session.execute(delete(Transaction).where(
                    Transaction.account_id == account_id, Transaction.hold.is_(True),
                    Transaction.time >= start, Transaction.time < end,
                    Transaction.id.not_in([item["id"] for item in items]),
                ))
                account.last_synced_at = end
                await session.commit()
            done += 1
            if on_progress:
                await on_progress(done, total)
    return created_count


async def backfill(
    session_factory: async_sessionmaker[AsyncSession],
    client,
    user_id: int,
    now_ts: int,
    initial_lookback: int = WINDOW,
) -> int:
    # Завжди щонайменше останнє вікно (той самий 1 запит): hold-и встигають оновитися або зникнути.
    async with session_factory() as session:
        plan = [
            (a.id, min(a.last_synced_at - BACKFILL_OVERLAP, now_ts - WINDOW)
             if a.last_synced_at else now_ts - initial_lookback)
            for a in await repo.tracked_accounts(session, user_id)
        ]
    created = 0
    for account_id, since in plan:
        created += await import_history(session_factory, client, [account_id], min(since, now_ts), now_ts)
    return created


async def refresh_accounts(session_factory: async_sessionmaker[AsyncSession], client, user_id: int) -> dict:
    """Баланси й кредитні ліміти з client-info."""
    info = await client.client_info()
    async with session_factory() as session:
        await repo.upsert_accounts(session, user_id, info)
        await session.commit()
    return info


async def ensure_webhook(
    session_factory: async_sessionmaker[AsyncSession], client, user_id: int, expected_url: str
) -> bool:
    info = await refresh_accounts(session_factory, client, user_id)
    if info.get("webHookUrl") == expected_url:
        return False
    await client.set_webhook(expected_url)
    return True
