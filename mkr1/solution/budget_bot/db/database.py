from sqlalchemy import Connection, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from budget_bot.db.models import Base

# колонки, додані після першого запуску (замість Alembic — див. план етапу 2)
_ADDED_COLUMNS = {
    "users": {
        "salary_pattern": "VARCHAR",
        "savings_monthly": "BIGINT NOT NULL DEFAULT 0",
        "savings_usd": "BIGINT NOT NULL DEFAULT 0",
        "protect_savings": "BOOLEAN NOT NULL DEFAULT 0",
    },
    "accounts": {
        "balance_at": "INTEGER",
    },
    "transactions": {
        "intent": "VARCHAR",
        "worth": "VARCHAR",
    },
    "recurring_payments": {
        "aliases": "VARCHAR",
        "unneeded": "BOOLEAN NOT NULL DEFAULT 0",
        "first_due": "VARCHAR",
        "total_payments": "INTEGER",
    },
}


def make_session_factory(url: str) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def _add_missing_columns(conn: Connection) -> None:
    insp = inspect(conn)
    for table, columns in _ADDED_COLUMNS.items():
        have = {c["name"] for c in insp.get_columns(table)}
        for name, ddl in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


async def init_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)
