"""Метрики використання: python -m eval.metrics --db <db> [--since 2026-11-16] [--user ID]

Читає ai_log, notifications_log, opportunity_tracks. Нічого не змінює. Виводить markdown-таблиці для звіту.
"""
import argparse
import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from budget_bot.db.database import make_session_factory
from budget_bot.db.models import AiLog, NotificationLog, OpportunityTrack

STATUSES = (("found", "показано"), ("trying", "спробую"), ("dismissed", "не зараз"), ("verified", "перевірено"))


def _tx_id(key: str) -> str:
    return key.split(":")[1]


async def collect(session, since_ts: int = 0, user_id: int | None = None) -> dict:
    def scope(stmt, model, time_col):
        stmt = stmt.where(time_col >= since_ts)
        return stmt.where(model.user_id == user_id) if user_id is not None else stmt

    # категоризація: лише ПЕРШИЙ результат на транзакцію (найраніший sent_at)
    stmt = select(NotificationLog.key, NotificationLog.sent_at).where(NotificationLog.key.like("aicat%"))
    if user_id is not None:
        stmt = stmt.where(NotificationLog.user_id == user_id)
    logs = (await session.execute(stmt)).all()
    # --since відбирає пропозиції за часом пропозиції; перший вибір береться незалежно від пізніших рядків
    suggested = {_tx_id(k) for k, ts in logs if k.startswith("aicat:") and ts >= since_ts}
    first: dict[str, tuple[int, str]] = {}
    for k, ts in logs:
        if k.startswith(("aicat-ok:", "aicat-fix:")):
            kind, tid = k.split(":")[0], _tx_id(k)
            if since_ts and tid not in suggested:
                continue
            if tid not in first or ts < first[tid][0]:
                first[tid] = (ts, kind)
    ok = sum(1 for _, kind in first.values() if kind == "aicat-ok")
    fix = len(first) - ok

    agent = {}
    ai_rows = (await session.execute(scope(select(AiLog), AiLog, AiLog.created_at))).scalars().all()
    for purpose in ("agent_ask", "agent_tips"):
        rows = [r for r in ai_rows if r.purpose == purpose]
        steps = []
        for r in rows:
            try:
                steps.append(len(json.loads(r.request).get("steps", [])))
            except (ValueError, AttributeError):
                pass
        agent[purpose] = {
            "runs": len(rows), "ok": sum(1 for r in rows if r.ok),
            "guard": sum(1 for r in rows if (r.response or "").startswith("guard")),
            "avg_steps": sum(steps) / len(steps) if steps else 0.0,
            "avg_cost": sum(r.cost_micro_usd for r in rows) / len(rows) / 1_000_000 if rows else 0.0}

    tracks = (await session.execute(scope(select(OpportunityTrack), OpportunityTrack,
                                          OpportunityTrack.created_at))).scalars().all()
    advice = {s: sum(1 for t in tracks if t.status == s) for s, _ in STATUSES}
    verified_sum = sum(t.result or 0 for t in tracks if t.status == "verified")
    return {"cat": {"suggested": len(suggested), "ok": ok, "fix": fix,
                    "accuracy": ok / (ok + fix) if ok + fix else None},
            "agent": agent, "advice": advice, "verified_sum": verified_sum}


def render(m: dict) -> str:
    c = m["cat"]
    acc = f"{c['accuracy']:.2f}" if c["accuracy"] is not None else "—"
    out = ["## Категоризація", "", "| Пропозицій | ✅ підтверджено | ✏️ виправлено | Точність | Підтверджено одним натиском (без вибору зі списку категорій) |",
           "|---|---|---|---|---|", f"| {c['suggested']} | {c['ok']} | {c['fix']} | {acc} | {c['ok']} |", "",
           "## Агент", "", "| Призначення | Запусків | ok | guard-відмов | Сер. кроків | Сер. вартість $ |",
           "|---|---|---|---|---|---|"]
    for p, a in m["agent"].items():
        out.append(f"| {p} | {a['runs']} | {a['ok']} | {a['guard']} | {a['avg_steps']:.1f} | {a['avg_cost']:.4f} |")
    out += ["", "## Поради", "", "| " + " | ".join(n for _, n in STATUSES) + " | Сума перевірених, грн/міс |",
            "|---|---|---|---|---|", "| " + " | ".join(str(m["advice"][s]) for s, _ in STATUSES)
            + f" | {m['verified_sum'] // 100} |"]
    return "\n".join(out) + "\n"


async def _main(args) -> None:
    try:
        from budget_bot.config import Settings
        tz = ZoneInfo(Settings().timezone)
    except Exception:   # немає .env/Settings: часовий пояс за замовчуванням
        tz = ZoneInfo("Europe/Kyiv")
    since = int(datetime.fromisoformat(args.since).replace(tzinfo=tz).timestamp()) if args.since else 0
    engine, factory = make_session_factory(f"sqlite+aiosqlite:///{args.db}")
    try:
        async with factory() as s:
            print(render(await collect(s, since, args.user)))
    finally:
        await engine.dispose()


def main() -> None:
    p = argparse.ArgumentParser(description="Метрики категоризації, агента і порад")
    p.add_argument("--db", default="eval/snapshot.db")
    p.add_argument("--since", help="РРРР-ММ-ДД")
    p.add_argument("--user", type=int)
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
