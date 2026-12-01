import pytest

from budget_bot import lazy_aiogram

lazy_aiogram.install()   # тести йдуть тим самим шляхом, що й бот на сервері

from budget_bot.db.database import init_db, make_session_factory


@pytest.fixture
async def session_factory(tmp_path):
    engine, factory = make_session_factory(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await init_db(engine)
    yield factory
    await engine.dispose()
