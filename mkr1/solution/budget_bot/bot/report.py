from datetime import datetime

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from budget_bot.bot.texts import format_report
from budget_bot.context import AppContext
from budget_bot.db import repo
from budget_bot.domain.analytics import build_report, month_bounds, parse_month_arg, shift_month

router = Router()


@router.message(Command("report"))
async def cmd_report(message: Message, command: CommandObject, ctx: AppContext) -> None:
    today = datetime.now(ctx.tz).date()
    try:
        year, month = parse_month_arg(command.args, today)
    except ValueError:
        await message.answer("Формат: /report, /report 9, /report 2026-09")
        return
    async with ctx.session_factory() as s:
        current = await repo.tx_rows(s, message.from_user.id, *month_bounds(year, month, ctx.tz))
        previous = []
        for delta in (-1, -2, -3):
            y, m = shift_month(year, month, delta)
            previous.append(await repo.tx_rows(s, message.from_user.id, *month_bounds(y, m, ctx.tz)))
        first = await repo.first_tx_time(s, message.from_user.id)
    data_from = datetime.fromtimestamp(first, ctx.tz).date() if first else None
    start_ts, end_ts = month_bounds(year, month, ctx.tz)
    now_ts = datetime.now(ctx.tz).timestamp()
    progress = (now_ts - start_ts) / (end_ts - start_ts) if start_ts <= now_ts < end_ts else None
    await message.answer(format_report(build_report(year, month, current, previous), data_from, progress))
