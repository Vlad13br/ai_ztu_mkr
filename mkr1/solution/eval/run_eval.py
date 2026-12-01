"""Оцінка агента: python -m eval.run_eval --db eval/snapshot.db --now 2026-11-20T12:00 [--user ID]

Працює на КОПІЇ бази (оригінал не змінюється). Курс у ToolBox фіксований (41.0), щоб запуски були повторюваними.
Ключі AI береться з Settings (.env) під час запуску; скрипт їх не друкує.
"""
import argparse
import asyncio
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot import lazy_aiogram

lazy_aiogram.install()

from sqlalchemy import select  # noqa: E402

from budget_bot.agent.guard import numbers_in  # noqa: E402
from budget_bot.agent.loop import run_agent  # noqa: E402
from budget_bot.agent.prompts import ASK_TASK  # noqa: E402
from budget_bot.agent.tools import ToolBox  # noqa: E402
from budget_bot.coach import SYSTEM  # noqa: E402
from budget_bot.db.database import init_db, make_session_factory  # noqa: E402
from budget_bot.db.models import User  # noqa: E402
from eval.questions import QUESTIONS, Q  # noqa: E402

TOLERANCE = 0.01
NONE_WORDS = ("не було", "не витрачав", "жодн", "немає", "нічого", "0 грн")
FIXED_RATE = 41.0


class FixedRates:
    async def get(self) -> float:
        return FIXED_RATE


@dataclass
class Result:
    question: str
    ok: bool
    steps: int
    seconds: float
    cost_usd: float
    note: str = ""


def _has(numbers: list[float], want: float) -> bool:
    """Текст агента без знака (numbers_in беззнакове), тому порівнюємо модулі; для малих чисел допустиме округлення до цілого."""
    w = abs(want)
    return any(abs(abs(n) - w) <= max(0.5, w * TOLERANCE) + 1e-9 for n in numbers)


async def run_eval(ai, ctx, user_id: int, now: datetime, questions: list[Q] | None = None,
                   deadline: float = 30) -> list[Result]:
    results = []
    for q in questions if questions is not None else QUESTIONS:
        t0 = time.monotonic()
        expected = await q.expect(ToolBox(ctx, user_id, now))
        if not expected:   # порожній еталон (помилка інструмента/немає ключа) не може «пройти» будь-яку відповідь
            results.append(Result(q.text, False, 0, time.monotonic() - t0, 0.0, "еталон порожній"))
            continue
        run = await run_agent(ai, SYSTEM, ASK_TASK, q.text, ToolBox(ctx, user_id, now), deadline)
        note = run.error or ""
        ok = run.error is None and run.text is not None
        if ok:
            got = numbers_in(run.text)
            said_none = any(w in run.text.lower() for w in NONE_WORDS)   # «витрат не було» = правильна відповідь «0»
            missing = [w for w in expected if not _has(got, w) and not (w == 0 and said_none)]
            ok = not missing
            note = "немає чисел: " + ", ".join(f"{m:g}" for m in missing) if missing else ""
        results.append(Result(q.text, ok, len(run.steps), time.monotonic() - t0,
                              run.cost_micro_usd / 1_000_000, note))
    return results


def render(results: list[Result], now: datetime) -> str:
    lines = [f"## Оцінка агента (now={now:%Y-%m-%d %H:%M})", "",
             "| Питання | Результат | Кроки | Сек | $ | Примітка |", "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r.question} | {'✅' if r.ok else '❌'} | {r.steps} | {r.seconds:.1f} | "
                     f"{r.cost_usd:.4f} | {r.note} |")
    good, total = sum(r.ok for r in results), len(results)
    cost = sum(r.cost_usd for r in results)
    lines += ["", f"**Підсумок:** {good}/{total} правильно ({good / total * 100:.0f}%), "
                  f"середньо {sum(r.steps for r in results) / total:.1f} кроків, "
                  f"{sum(r.seconds for r in results) / total:.1f} с, ${cost / total:.4f} за питання."
              if total else "**Підсумок:** немає питань."]
    return "\n".join(lines) + "\n"


async def _eval_model(settings, model: str | None, db: Path, user_id: int | None, now: datetime,
                      deadline: float) -> tuple[str, list[Result]]:
    from budget_bot.ai.client import OpenAIClient
    chain = settings.ai_chain(model)
    ai = OpenAIClient(chain, timeout=deadline, deadline=deadline)
    if not ai.enabled:
        raise SystemExit("AI не налаштований (ключі в .env)")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "eval.db"
        shutil.copy(db, copy)
        engine, factory = make_session_factory(f"sqlite+aiosqlite:///{copy}")
        await init_db(engine)
        try:
            if user_id is None:
                async with factory() as s:
                    ids = list(await s.scalars(select(User.id)))
                if len(ids) != 1:
                    raise SystemExit(f"у базі {len(ids)} користувачів, вкажи --user")
                user_id = ids[0]
            ctx = SimpleNamespace(tz=now.tzinfo, session_factory=factory, rates=FixedRates(), ai=ai)
            results = await run_eval(ai, ctx, user_id, now, deadline=deadline)
        finally:
            await engine.dispose()
            await ai.aclose()
    return model or chain[0].model, results


def summary(rows: list[tuple[str, list[Result]]]) -> str:
    """Порівняльна таблиця моделей: точність, кроки, час і ціна на питання."""
    lines = ["| Модель | Правильно | Кроки | Сек/питання | $/питання |", "|---|---|---|---|---|"]
    for model, res in rows:
        n = len(res) or 1
        good = sum(r.ok for r in res)
        lines.append(f"| {model} | {good}/{len(res)} ({good / n:.0%}) | {sum(r.steps for r in res) / n:.1f} | "
                     f"{sum(r.seconds for r in res) / n:.1f} | {sum(r.cost_usd for r in res) / n:.4f} |")
    return "\n".join(lines) + "\n"


async def _main(args) -> None:
    from budget_bot.config import Settings
    settings = Settings()
    now = datetime.fromisoformat(args.now).replace(tzinfo=ZoneInfo(settings.timezone))
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    rows = []
    for model in args.model or [None]:
        name, results = await _eval_model(settings, model, Path(args.db), args.user, now, args.deadline)
        text = render(results, now).replace("## Оцінка агента", f"## Оцінка агента: {name}", 1)
        print(text)
        suffix = f"-{name}" if args.model else ""
        (out / f"{now:%Y-%m-%d}{suffix}.md").write_text(text, encoding="utf-8")
        rows.append((name, results))
    if len(rows) > 1:
        table = summary(rows)
        print(table)
        (out / f"{now:%Y-%m-%d}-models.md").write_text(f"## Агент: порівняння моделей (now={now:%Y-%m-%d})\n\n"
                                                       + table, encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description="Оцінка точності агента на копії бази")
    p.add_argument("--db", default="eval/snapshot.db")
    p.add_argument("--now", required=True, help="2026-11-20T12:00")
    p.add_argument("--user", type=int, default=None)
    p.add_argument("--model", action="append", help="модель агента; можна кілька разів для порівняння")
    p.add_argument("--deadline", type=float, default=30, help="секунд на одне питання")
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
