"""Оцінка AI-категоризації: python -m eval.categorize_eval --db eval/snapshot.db --model gpt-4.1-mini [--model ...]

Бере покупки з відомою категорією, вдає, що вони в «Іншому», і питає модель (той самий suggest_category, що в боті).
Правильно = модель назвала категорію, яка стоїть у базі. Працює на КОПІЇ бази; ключі з .env не друкуються.
"""
import argparse
import asyncio
import random
import shutil
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from budget_bot import lazy_aiogram

lazy_aiogram.install()

from sqlalchemy import select  # noqa: E402

from budget_bot.agent.categorize import suggest_category  # noqa: E402
from budget_bot.db.database import init_db, make_session_factory  # noqa: E402
from budget_bot.db.models import AiLog, Transaction, User  # noqa: E402
from budget_bot.domain.categories import OTHER, TRANSFERS, is_excluded  # noqa: E402

PER_CATEGORY = 4


def sample(rows: list[Transaction], n: int, seed: int) -> list[Transaction]:
    """До PER_CATEGORY покупок з кожної категорії (щоб рідкісні теж потрапили), далі випадкові — разом n."""
    rng = random.Random(seed)
    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r.category].append(r)
    picked = []
    for cat in sorted(by_cat):
        picked += rng.sample(by_cat[cat], min(PER_CATEGORY, len(by_cat[cat])))
    rest = [r for r in rows if r not in picked]
    picked += rng.sample(rest, max(0, min(n - len(picked), len(rest))))
    rng.shuffle(picked)
    return picked[:n]


async def eval_model(settings, model: str, db: Path, n: int, seed: int) -> dict:
    from budget_bot.ai.client import OpenAIClient
    ai = OpenAIClient(settings.ai_chain(model), timeout=20, deadline=20)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "cat.db"
        shutil.copy(db, copy)
        engine, factory = make_session_factory(f"sqlite+aiosqlite:///{copy}")
        await init_db(engine)
        try:
            async with factory() as s:
                rows = list(await s.scalars(select(Transaction).where(
                    Transaction.amount < 0, Transaction.excluded.is_(False),
                    Transaction.category.not_in([OTHER, TRANSFERS]))))
                user_id = (await s.scalars(select(User.id))).one()   # копія бази одного користувача
            rows = [r for r in rows if not is_excluded(r.category)]
            ctx = SimpleNamespace(session_factory=factory, ai_fast=ai)
            good, none, seconds, wrong = 0, 0, 0.0, []
            for tx in sample(rows, n, seed):
                fake = SimpleNamespace(id=tx.id, time=tx.time, description=tx.description, mcc=tx.mcc,
                                       amount=tx.amount, category=OTHER)
                t0 = time.monotonic()
                got = await suggest_category(ctx, user_id, fake)
                seconds += time.monotonic() - t0
                if got == tx.category:
                    good += 1
                elif got is None:
                    none += 1
                else:
                    wrong.append(f"{tx.category} → {got}")
            async with factory() as s:
                logs = list(await s.scalars(select(AiLog).where(AiLog.purpose == "categorize")))
        finally:
            await engine.dispose()
            await ai.aclose()
    total = len(logs) or 1
    return {"model": model, "n": len(logs), "good": good, "none": none, "wrong": wrong,
            "sec": seconds / total, "usd": sum(lg.cost_micro_usd for lg in logs) / 1e6 / total}


def render(results: list[dict]) -> str:
    lines = ["| Модель | Правильно | Без відповіді | Сек | $/покупка |", "|---|---|---|---|---|"]
    for r in results:
        n = r["n"] or 1
        lines.append(f"| {r['model']} | {r['good']}/{r['n']} ({r['good'] / n:.0%}) | {r['none']} | "
                     f"{r['sec']:.1f} | {r['usd']:.5f} |")
    for r in results:
        if r["wrong"]:
            lines.append(f"\n{r['model']}, помилки: " + "; ".join(r["wrong"]))
    return "\n".join(lines) + "\n"


async def _main(args) -> None:
    from budget_bot.config import Settings
    settings = Settings()
    results = [await eval_model(settings, m, Path(args.db), args.n, args.seed) for m in args.model]
    text = f"## AI-категоризація: порівняння моделей ({args.n} покупок, seed={args.seed})\n\n" + render(results)
    print(text)
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    (out / "categorize-models.md").write_text(text, encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description="Оцінка AI-категоризації на копії бази")
    p.add_argument("--db", default="eval/snapshot.db")
    p.add_argument("--model", action="append", required=True)
    p.add_argument("--n", type=int, default=60)
    p.add_argument("--seed", type=int, default=1)
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
