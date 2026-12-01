from sqlalchemy import inspect, text

from budget_bot.db.database import init_db, make_session_factory


async def test_init_db_adds_new_user_columns_to_old_schema(tmp_path):
    engine, _ = make_session_factory(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE users (id BIGINT PRIMARY KEY, mono_token_enc VARCHAR, mono_client_id VARCHAR, "
            "webhook_secret VARCHAR UNIQUE NOT NULL, payday INTEGER NOT NULL, "
            "quiet_from INTEGER NOT NULL, quiet_to INTEGER NOT NULL)"))
        await conn.execute(text("INSERT INTO users VALUES (1, NULL, NULL, 's', 1, 23, 8)"))
        await conn.execute(text(
            "CREATE TABLE accounts (id VARCHAR PRIMARY KEY, user_id BIGINT NOT NULL, kind VARCHAR NOT NULL, "
            "type VARCHAR, title VARCHAR NOT NULL, currency_code INTEGER NOT NULL, balance BIGINT NOT NULL, "
            "credit_limit BIGINT NOT NULL, goal BIGINT, tracked BOOLEAN NOT NULL, last_synced_at INTEGER)"))
        await conn.execute(text(
            "CREATE TABLE transactions (id VARCHAR PRIMARY KEY, account_id VARCHAR NOT NULL, time INTEGER NOT NULL, "
            "amount BIGINT NOT NULL, operation_amount BIGINT NOT NULL, currency_code INTEGER NOT NULL, "
            "balance BIGINT NOT NULL, mcc INTEGER NOT NULL, original_mcc INTEGER NOT NULL, hold BOOLEAN NOT NULL, "
            "cashback BIGINT NOT NULL, commission BIGINT NOT NULL, description VARCHAR NOT NULL, "
            "counter_name VARCHAR, comment VARCHAR, category VARCHAR NOT NULL, excluded BOOLEAN NOT NULL, mark VARCHAR)"))
    await init_db(engine)
    await init_db(engine)  # повторний запуск нічого не ламає
    async with engine.connect() as conn:
        cols = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("users")})
        tx_cols = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("transactions")})
        acc_cols = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("accounts")})
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        row = (await conn.execute(text("SELECT savings_monthly, salary_pattern, savings_usd FROM users"))).one()
    await engine.dispose()
    assert {"salary_pattern", "savings_monthly", "savings_usd"} <= cols
    assert "balance_at" in acc_cols
    assert "intent" in tx_cols
    assert "ai_log" in tables
    assert {"limits", "recurring_payments", "notifications_log"} <= tables
    assert tuple(row) == (0, None, 0)   # старим користувачам план не нав'язуємо
