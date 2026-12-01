"""Демо без Monobank і Telegram: вигадані витрати за 120 днів + ті самі агент, поради й категоризація, що в боті.

    python -m budget_bot.demo seed                 # створити demo.db (перезаписує)
    python -m budget_bot.demo ask "скільки я витратив на таксі за 30 днів?"
    python -m budget_bot.demo tips                 # поради «Причина / Дія / економія»
    python -m budget_bot.demo categorize           # AI-категорія для незрозумілої покупки
    python -m budget_bot.demo log                  # останні AI-запити: кроки, інструменти, ціна
    python -m budget_bot.demo chat                 # діалог: питання, /tips, /cat, /log, exit

Ключ AI — OPENAI_API_KEY (або OPENAI_API_KEYS / AI_PROVIDERS, як у боті) у змінних середовища чи .env.
Без ключа демо працює, але показує шаблонні відповіді коду (так бот поводиться, коли AI недоступний).
"""
import argparse
import asyncio
import html
import os
import random
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot import lazy_aiogram

lazy_aiogram.install()

from pydantic import Field  # noqa: E402
from pydantic_settings import BaseSettings, SettingsConfigDict  # noqa: E402
from sqlalchemy import select  # noqa: E402

from budget_bot.agent.categorize import CATEGORIZE_MODEL, suggest_category  # noqa: E402
from budget_bot.ai.client import OPENAI_BASE_URL, OpenAIClient, Provider  # noqa: E402
from budget_bot.config import AIProvider  # noqa: E402
from budget_bot.db import repo  # noqa: E402
from budget_bot.db.database import init_db, make_session_factory  # noqa: E402
from budget_bot.db.models import Account, CategoryRule, Transaction  # noqa: E402
from budget_bot.domain.categories import INSTALLMENT, OTHER  # noqa: E402
from budget_bot.domain.recurring import detect_recurring  # noqa: E402
from budget_bot.ingest import ingest_item  # noqa: E402

DEMO_USER = 1
DAYS = 120
TZ = ZoneInfo("Europe/Kyiv")
FIXED_RATE = 41.0          # курс $ фіксований: демо не ходить у мережу по курс
CARD_BALANCE = 3_000_000   # 30 000 грн на картці зараз
INSTALLMENT_DESC = "Платіж RozetkaPay"
UNCLEAR_SHOP = "Lviv Croissants"   # знайома кав'ярня, але з невідомим MCC → «Інше» → AI-категорія
# день місяця → (грн, MCC, опис): регулярні платежі, які бот сам знаходить як «регулярні»
MONTHLY = {3: (300, 4814, "Київстар"), 7: (279, 5815, "Netflix"), 12: (169, 5815, "Spotify"),
           15: (2633, 0, INSTALLMENT_DESC), 20: (1450, 4900, "Комунальні послуги")}
MONTHLY_DESCS = {desc for _, _, desc in MONTHLY.values()}


class DemoSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str = ""
    openai_api_keys: list[str] = Field(default_factory=list)
    openai_model: str = "gpt-5.6-luna"
    ai_providers: list[AIProvider] = Field(default_factory=list)

    def chain(self, model: str | None = None) -> list[Provider]:
        keys = [k for k in [self.openai_api_key, *self.openai_api_keys] if k]
        return ([Provider(p.base_url, p.key, p.model, tuple(p.price) if p.price else None) for p in self.ai_providers]
                + [Provider(OPENAI_BASE_URL, k, model or self.openai_model) for k in keys])


class FixedRates:
    async def get(self) -> float:
        return FIXED_RATE


# ---------- вигадані дані ----------

def _at(d: date, hour: int, minute: int) -> int:
    return int(datetime.combine(d, time(hour, minute), TZ).timestamp())


def demo_items(now: datetime, seed: int = 42) -> list[dict]:
    """Виписка у форматі Monobank. Історія: останні 30 днів — часті таксі на роботу до 9:00 і вечірня доставка;
    до того — рідко. Решта (продукти, кафе, підписки, розстрочка) рівна."""
    rng = random.Random(seed)
    items: list[dict] = []
    now_ts = int(now.timestamp())

    def add(d: date, hour: int, minute: int, uah: float, mcc: int, desc: str) -> None:
        ts = _at(d, hour, minute)
        if ts <= now_ts:
            items.append({"id": f"demo-{len(items) + 1}", "time": ts, "amount": round(uah * 100), "mcc": mcc,
                          "description": desc, "balance": 0, "currencyCode": 980})

    today = now.date()
    for back in range(DAYS, -1, -1):
        d = today - timedelta(days=back)
        recent = back < 30
        weekday = d.weekday() < 5
        if d.day == 1:
            add(d, 10, 5, 55_000, 4829, "Зарплата ТОВ «Демо»")
        if d.day in MONTHLY:
            uah, mcc, desc = MONTHLY[d.day]
            add(d, 9, 30, -uah, mcc, desc)
        if back % 2 == 0:                                           # продукти: рівно, раз на 2 дні
            add(d, rng.randint(18, 20), rng.randint(0, 59), -rng.randint(500, 800), 5411,
                rng.choice(["Сільпо", "АТБ", "Novus"]))
        if rng.random() < 0.35:
            add(d, rng.choice([12, 13, 17, 18]), rng.randint(0, 59), -rng.randint(90, 380),
                rng.choice([5814, 5812]), rng.choice(["Aroma Kava", UNCLEAR_SHOP, "Пузата Хата"]))
        if weekday and rng.random() < (0.65 if recent else 0.12):   # таксі на роботу
            add(d, rng.choice([7, 8, 8]), rng.randint(30, 55), -rng.randint(170, 330), 4121,
                rng.choice(["Uklon", "Bolt"]))
        if rng.random() < 0.07:
            add(d, rng.randint(19, 22), rng.randint(0, 59), -rng.randint(150, 280), 4121, "Uklon")
        if rng.random() < (0.5 if recent else 0.15):                # вечірня доставка
            add(d, rng.randint(21, 22), rng.randint(0, 59), -rng.randint(280, 650), 5814, "Glovo")
        if weekday and rng.random() < 0.3:                          # метро
            add(d, 8, rng.randint(0, 40), -8, 4111, "Київський метрополітен")
        if rng.random() < 0.03:
            add(d, 15, rng.randint(0, 59), -rng.randint(600, 3500), 5732, "Rozetka")
        if rng.random() < 0.05:
            add(d, 16, rng.randint(0, 59), -rng.randint(300, 1500), 4829, "Олена К.")
    # незрозумілі покупки: знайома кав'ярня з невідомим MCC (остання — найсвіжіша) і пошта
    add(today - timedelta(days=4), 9, 10, -145, 7399, UNCLEAR_SHOP)
    add(today - timedelta(days=2), 14, 0, -120, 4215, "Нова Пошта")
    last = min(now, datetime.combine(today, time(9, 0), TZ)) - timedelta(minutes=5)
    add(last.date(), last.hour, last.minute, -165, 7399, UNCLEAR_SHOP)
    items.sort(key=lambda it: it["time"])
    balance = CARD_BALANCE   # залишок після кожної операції — назад від поточного
    for it in reversed(items):
        it["balance"] = balance
        balance -= it["amount"]
    return items


async def seed(db_path: Path, now: datetime) -> int:
    """Створює демо-базу з нуля через справжній інгест (категорії рахує той самий код, що й для Monobank)."""
    if db_path.exists():
        db_path.unlink()
    engine, factory = make_session_factory(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    try:
        async with factory() as s:
            await repo.get_or_create_user(s, DEMO_USER)
            card = Account(id="demo-card", user_id=DEMO_USER, kind="card", type="black", title="Чорна картка",
                           currency_code=980, balance=CARD_BALANCE, credit_limit=0, tracked=True)
            jar = Account(id="demo-jar", user_id=DEMO_USER, kind="jar", type=None, title="Подушка",
                          currency_code=980, balance=9_000_000, credit_limit=0, tracked=False)
            s.add_all([card, jar, CategoryRule(user_id=DEMO_USER, field="description", pattern="rozetkapay",
                                               category=INSTALLMENT)])
            await s.flush()
            items = demo_items(now)
            for item in items:
                await ingest_item(s, card, item)
            rows = await repo.tx_rows(s, DEMO_USER, 0, int(now.timestamp()) + 1)
            await repo.sync_recurring(s, DEMO_USER, detect_recurring(rows, now.date(), TZ))
            for p in await repo.recurring_list(s, DEMO_USER):
                p.confirmed = p.description in MONTHLY_DESCS
                if p.description == INSTALLMENT_DESC:   # розстрочка на 12 платежів — не «можливість зекономити»
                    first = now.date() - timedelta(days=DAYS)
                    p.first_due, p.total_payments = first.replace(day=15).isoformat(), 12
            await s.commit()
        return len(items)
    finally:
        await engine.dispose()


# ---------- виконання ----------

def plain(text: str) -> str:
    """HTML Telegram → термінал."""
    return html.unescape(re.sub(r"</?(b|i|code|u|s|a)( [^>]*)?>", "", text))


def buttons(keyboard) -> str:
    if keyboard is None:
        return ""
    return "  ".join(f"[{b.text}]" for row in keyboard.inline_keyboard for b in row)


async def open_ctx(db_path: Path, settings: DemoSettings | None = None):
    settings = settings or DemoSettings()
    engine, factory = make_session_factory(f"sqlite+aiosqlite:///{db_path}")
    await init_db(engine)
    ctx = SimpleNamespace(
        tz=TZ, session_factory=factory, rates=FixedRates(), advice_cache={},
        ai=OpenAIClient(settings.chain(), timeout=20, deadline=30),
        ai_fast=OpenAIClient(settings.chain(CATEGORIZE_MODEL), timeout=5, deadline=5))
    return engine, ctx


async def close_ctx(engine, ctx) -> None:
    await ctx.ai.aclose()
    await ctx.ai_fast.aclose()
    await engine.dispose()


async def do_ask(ctx, question: str) -> str:
    from budget_bot.bot.control import ask_reply
    return plain(await ask_reply(ctx, DEMO_USER, question.strip()[:300]))


async def do_tips(ctx, now: datetime) -> str:
    from budget_bot.bot.opportunities import advice_messages
    parts = [plain(text) + (f"\n{buttons(kb)}" if kb else "") for text, kb in await advice_messages(ctx, DEMO_USER, now)]
    return "\n\n".join(parts) or "Порад немає: витрати в межах звичного."


async def do_categorize(ctx) -> str:
    from budget_bot.bot.notify import notification
    async with ctx.session_factory() as s:
        tx = await s.scalar(select(Transaction).where(Transaction.category == OTHER, Transaction.amount < 0)
                            .order_by(Transaction.time.desc()).limit(1))
    if tx is None:
        return "Немає покупок у «Інше»."
    suggestion = await suggest_category(ctx, DEMO_USER, tx)
    text, kb = notification(tx, suggestion)
    note = "" if suggestion else "\n(AI не запропонував категорію — бот просить обрати вручну)"
    return f"{plain(text)}\n{buttons(kb)}{note}"


async def do_log(ctx) -> str:
    from budget_bot.bot.texts import format_ai_log
    async with ctx.session_factory() as s:
        logs = await repo.recent_ai_logs(s, DEMO_USER, limit=5)
        count, cost = await repo.ai_usage_since(s, DEMO_USER, 0)
    return plain(format_ai_log(logs, count, cost, TZ))


async def run(args) -> int:
    now = datetime.now(TZ)
    db = Path(args.db)
    if args.cmd == "seed" or not db.exists():
        n = await seed(db, now)
        print(f"Демо-база {db}: {n} операцій за {DAYS} днів.")
        if args.cmd == "seed":
            return 0
    engine, ctx = await open_ctx(db)
    try:
        if not ctx.ai.enabled:
            print("⚠️ Ключ AI не задано (OPENAI_API_KEY) — показую шаблонні відповіді коду.\n", file=sys.stderr)
        if args.cmd == "ask":
            print(await do_ask(ctx, " ".join(args.question)))
        elif args.cmd == "tips":
            print(await do_tips(ctx, now))
        elif args.cmd == "categorize":
            print(await do_categorize(ctx))
        elif args.cmd == "log":
            print(await do_log(ctx))
        elif args.cmd == "chat":
            await chat(ctx, now)
    finally:
        await close_ctx(engine, ctx)
    return 0


async def chat(ctx, now: datetime) -> None:
    print("Питай про витрати. Команди: /tips, /cat, /log, exit.")
    loop = asyncio.get_running_loop()
    while True:
        line = (await loop.run_in_executor(None, lambda: input("\n> "))).strip()
        if line in ("exit", "quit", "/exit"):
            return
        if not line:
            continue
        handlers = {"/tips": lambda: do_tips(ctx, now), "/cat": lambda: do_categorize(ctx), "/log": lambda: do_log(ctx)}
        print(await (handlers[line]() if line in handlers else do_ask(ctx, line)))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m budget_bot.demo", description="Демо бюджет-бота без Monobank і Telegram")
    p.add_argument("--db", default=os.environ.get("DEMO_DB", "demo.db"), help="шлях до демо-бази (типово demo.db)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed", help="створити демо-базу заново")
    ask = sub.add_parser("ask", help="питання агенту")
    ask.add_argument("question", nargs="+")
    for name, text in [("tips", "поради"), ("categorize", "AI-категорія для «Інше»"),
                       ("log", "журнал AI-запитів"), ("chat", "діалог")]:
        sub.add_parser(name, help=text)
    args = p.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (KeyboardInterrupt, EOFError):
        return 0


if __name__ == "__main__":
    sys.exit(main())
