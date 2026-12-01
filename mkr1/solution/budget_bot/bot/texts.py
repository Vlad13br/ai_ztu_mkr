from datetime import date, datetime, tzinfo
from html import escape

from budget_bot.budget import BudgetSnapshot
from budget_bot.db.models import Transaction
from budget_bot.domain.analytics import MonthReport, TxRow
from budget_bot.domain.anomalies import Anomaly
from budget_bot.domain.categories import EMOJI, INSTALLMENT
from budget_bot.domain.goals import goal_text, result_text
from budget_bot.domain.groups import GROUP_LABELS, GroupSplit
from budget_bot.domain.money import fmt_uah, fmt_usd
from budget_bot.domain.opportunities import EFFORT_LABELS
from budget_bot.domain.recurring import installment_dues, payments_left
from budget_bot.domain.tips import plural
from budget_bot.domain.verdict import NO, SAVINGS, YES, YES_BUT, PriceRange, Verdict

MONTHS_UA = ["Січень", "Лютий", "Березень", "Квітень", "Травень", "Червень",
             "Липень", "Серпень", "Вересень", "Жовтень", "Листопад", "Грудень"]


def _scaled(value: int | None, scale: float) -> int | None:
    if value is None or scale >= 1:
        return value
    value = round(value * scale)
    return value - value % 100  # без копійок у прорахованих оцінках


def _trend(current: int, previous: int | None) -> str:
    if not previous:
        return ""
    change = round((current - previous) * 100 / previous)
    arrow = "↑" if change > 0 else "↓" if change < 0 else "→"
    return f" (сер. за 3 міс.: {fmt_uah(previous)}, {arrow}{abs(change)}%)"


def format_report(report: MonthReport, data_from: date | None = None, month_progress: float | None = None) -> str:
    """month_progress < 1 — поточний місяць: середнє порівнюємо за стільки ж днів, а не за цілий місяць."""
    title = f"📊 <b>{MONTHS_UA[report.month - 1]} {report.year}</b>"
    scale = month_progress if month_progress is not None and month_progress < 1 else 1.0
    if scale < 1:
        title += f"\n⏳ Місяць триває ({round(scale * 100)}%) — середнє показую за стільки ж днів"
    if data_from is not None and (data_from.year, data_from.month) == (report.year, report.month) \
            and data_from.day > 1:
        title += f"\n⚠️ Дані є лише з {fmt_date(data_from)} — місяць неповний"
    if not report.categories:
        return f"{title}\n\nЗа цей місяць витрат не знайдено."

    lines = [title, "", f"Витрачено: <b>{fmt_uah(report.total_spent)}</b>"
                        f"{_trend(report.total_spent, _scaled(report.prev_avg_total, scale))}", ""]
    for c in report.categories:
        avg = f" · сер. {fmt_uah(_scaled(c.avg_prev, scale))}" if c.avg_prev is not None else ""
        lines.append(f"{EMOJI.get(c.category, '•')} {escape(c.category)} — "
                     f"{fmt_uah(c.spent)} ({round(c.share * 100)}%){avg}")
    if report.top_merchants:
        lines += ["", "🏪 <b>Топ магазинів:</b>"]
        lines += [f"{i}. {escape(name)} — {fmt_uah(v)}" for i, (name, v) in enumerate(report.top_merchants, 1)]
    lines.append("")
    if report.saved:
        lines.append(f"💰 Відкладено в банки: <b>{fmt_uah(report.saved)}</b>")
    if report.cashback:
        lines.append(f"🎁 Кешбек: {fmt_uah(report.cashback)}")
    return "\n".join(lines).rstrip()


def format_tx_message(tx: Transaction) -> str:
    emoji = EMOJI.get(tx.category, "•")
    lines = [f"💸 <b>{fmt_uah(tx.amount)}</b> · {escape(tx.description)}",
             f"{emoji} {escape(tx.category)}"]
    if tx.comment:
        lines.append(f"💬 {escape(tx.comment)}")
    if tx.hold:
        lines.append("⏳ в обробці")
    lines.append(f"Баланс: {fmt_uah(tx.balance)}")
    return "\n".join(lines)


MONTHS_GEN = ["січня", "лютого", "березня", "квітня", "травня", "червня",
              "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]


def fmt_date(d: date) -> str:
    return f"{d.day} {MONTHS_GEN[d.month - 1]}"


TELEGRAM_LIMIT = 4000   # Telegram ріже на 4096 символах — із запасом на HTML


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Довгий текст — кількома повідомленнями, по абзацах (тег HTML не розрізаємо посеред рядка)."""
    parts, current = [], ""
    for para in text.split("\n"):
        while len(para) > limit:   # надзвичайно довгий рядок — ріжемо як є
            if current:
                parts.append(current)
                current = ""
            parts.append(para[:limit])
            para = para[limit:]
        candidate = f"{current}\n{para}" if current else para
        if len(candidate) > limit:
            parts.append(current)
            current = para
        else:
            current = candidate
    return [p for p in parts + [current] if p.strip()]


def _num(kop: int) -> str:
    return f"{(kop - kop % 100) // 100:,}".replace(",", " ")


def _whole(kop: int) -> str:
    return fmt_uah(kop - kop % 100 if kop >= 0 else kop)  # без копійок у підсумках


def _yesterday_line(s: BudgetSnapshot) -> list[str]:
    if s.yesterday_spent is None or abs(s.limit_delta) < 1_000:
        return []
    if s.limit_delta > 0:
        return [f"↗️ Вчора зекономив (витратив {_whole(s.yesterday_spent)}) — тому сьогодні на "
                f"{_whole(s.limit_delta)} більше"]
    return [f"↘️ Вчора перевитратив (витратив {_whole(s.yesterday_spent)}) — тому сьогодні на "
            f"{_whole(-s.limit_delta)} менше"]


def format_today(s: BudgetSnapshot) -> str:
    head = f"☀️ <b>На щоденні покупки сьогодні: {_whole(s.left_today)}</b>"
    if s.spent_today > 0:
        head += f" (вже витратив {_whole(s.spent_today)})"
    lines = [head, *_yesterday_line(s)]
    short = s.upcoming - s.available   # free_pool містить повернені сьогоднішні — для нестачі не годиться
    if short > 0:
        lines.append(f"⚠️ До зарплати вже бракує {_whole(short)} на обовʼязкове")
    return "\n".join(lines + _snapshot_warnings(s))


def _snapshot_warnings(s: BudgetSnapshot) -> list[str]:
    lines = []
    if s.period.late:
        lines.append("⏳ Зарплати ще немає — рахую, ніби прийде за 3 дні.")
    if s.usd_missing:
        lines.append("ℹ️ Немає курсу долара — доларовий рахунок не враховано.")
    if s.needs_income:
        lines.append("✍️ Введи зарплату за місяць: /income 1050")
    return lines


def _minus(kop: int) -> str:
    return f"−{_whole(kop)}"


def format_overview(s: BudgetSnapshot) -> str:
    lines = [f"📊 <b>Загальна картина</b> · до зарплати {s.days_left} дн. (~{fmt_date(s.period.next_payday)})", ""]
    if s.income_uah is not None:
        # режим «моя зарплата»: гроші на картках понад зарплату (резерв на податки тощо) не показуються й не рахуються
        lines.append(f"💵 Із зарплати лишилось: {_whole(s.available)}")
        if s.jars_total:
            lines.append(f"🏦 У банках (відкладено): {_whole(s.jars_total)}")
    else:
        lines.append(f"💳 На картках і в банках: {_whole(s.cards_total + s.jars_total)}")
        if s.jars_total:
            lines.append(f"   з них у банках (відкладено): {_whole(s.jars_total)}")
    if s.income_uah is None and s.jars_total:
        lines.append(f"   = вільні кошти: {_whole(s.available)}")
    if s.upcoming:
        lines += [f"📌 Обовʼязкові платежі до зарплати: {_minus(s.upcoming)}",
                  f"   = після обовʼязкових: {_whole(s.available - s.upcoming)}"]
    lines.append(f"🛒 На щоденні покупки: <b>{_whole(s.per_day)}/день</b>")
    if s.savings_monthly:
        plan = (f"{fmt_usd(s.savings_usd)} ≈ {_whole(s.savings_monthly)}" if s.savings_usd
                else _whole(s.savings_monthly))
        lines.append(f"🐷 Мета відкласти {plan}: відкладено {_whole(s.saved)}"
                     + (f", ще {_whole(s.savings_left)} — якщо вийде" if s.savings_left else " ✅"))
    h = s.habit
    if h is not None:
        lines += ["", "💰 <b>Бюджет до зарплати</b>",
                  f"🟢 Безпечний ліміт на щодень: {_whole(h.safe_per_day)}/день",
                  f"📊 Твій звичний темп на щодень: {_whole(h.habit_per_day)}/день"
                  + ("" if h.from_history else " (за цей період — історії ще мало)")]
        if h.overshoot > 0:
            lines.append(f"⚠️ За звичного темпу перевищиш бюджет приблизно на {_whole(h.overshoot)}.")
            if h.risky:
                lines.append(f"Найбільший ризик — {' та '.join(escape(c.lower()) for c in h.risky)}.")
        else:
            lines.append(f"✅ У звичному темпі вкладешся, лишиться ~{_whole(-h.overshoot)}.")
    return "\n".join(lines + _snapshot_warnings(s))


def format_salary_breakdown(s: BudgetSnapshot) -> str:
    """Із чого складається «на життя»: на руки − уже витрачене − обовʼязкові до зарплати."""
    if s.income_uah is not None:
        lines = [f"На руки: {_whole(s.income_uah)}"]
        if s.income_uah - s.available > 0:
            lines.append(f"− вже витрачено: {_whole(s.income_uah - s.available)}")
    else:
        lines = [f"На картках: {_whole(s.available)}"]
    sums: dict[str, int] = {}
    for name, amount in s.upcoming_items:   # два строки того самого платежу — одним рядком
        sums[name] = sums.get(name, 0) + amount
    lines += [f"− {escape(name)}: {_whole(amount)}" for name, amount in sums.items()]
    lines.append(f"= на життя <b>{_whole(s.available - s.upcoming)}</b> → ~{_whole(s.per_day)}/день")
    if s.savings_left:
        lines.append(f"💰 Мета — відкласти {_whole(s.savings_left)}")
    if s.usd_missing:
        lines.append("ℹ️ Не вдалося отримати курс долара — доларовий рахунок не враховано.")
    if s.needs_income:
        lines.append("\n✍️ Скільки з цього твоє? Напиши суму в доларах: /income 1050")
    return "\n".join(lines)


def format_salary_notice(s: BudgetSnapshot) -> str:
    return (f"💵 <b>Зарплата прийшла!</b> Новий період до ~{fmt_date(s.period.next_payday)}.\n"
            + format_salary_breakdown(s))


def format_pace_alert(threshold: int, s: BudgetSnapshot) -> str:
    pool = s.life_pool or 0
    day_no = (s.today - s.period.start).days + 1
    total = (s.period.next_payday - s.period.start).days
    pct = round(s.spent_period * 100 / pool) if pool > 0 else threshold
    return (f"⚠️ <b>Пішло {pct}% грошей на життя</b> ({_whole(s.spent_period)} з {_whole(pool)}), "
            f"а минуло лише {round(min(day_no, total) * 100 / total)}% періоду ({day_no}-й день з {total}).\n"
            f"Лишилось {_whole(max(0, s.available - s.upcoming))} на {s.days_left} дн. — ~{_whole(s.per_day)}/день.")


def format_limit_alert(category: str, threshold: int, spent: int, limit: int,
                       day_no: int, period_days: int) -> str:
    head = (f"🚨 <b>{escape(category)}: ліміт перевищено</b>" if threshold >= 100
            else f"⚠️ <b>{escape(category)}: вже {threshold}% ліміту</b>")
    return (f"{EMOJI.get(category, '•')} {head}\n"
            f"Витрачено {_whole(spent)} з {_whole(limit)}, а зараз лише {day_no}-й день з {period_days}.")


def format_limits(daily: list[tuple[str, int, int, bool]], big: list[tuple[str, int, int | None]],
                  off: list[str] = ()) -> str:
    out = ["🎯 <b>Ліміти на щоденне</b> (звичний рівень за 3 міс., ✍️ — твій)", ""]
    for category, spent, limit, manual in daily:
        out.append(f"{EMOJI.get(category, '•')} {escape(category)}: {_whole(spent)} з {_whole(limit)} "
                   f"({round(spent * 100 / limit)}%)" + (" ✍️" if manual else ""))
    if off:
        out.append("🔕 Вимкнено: " + ", ".join(escape(c) for c in off))
    if not daily and not off:
        out.append("Історії ще замало — ліміти зʼявляться, щойно буде хоча б місяць покупок.")
    if big:
        out += ["", "🛍 <b>Великі й разові</b> — без ліміту: витрачено · зазвичай за місяць"]
        for category, spent, usual in big:
            norm = ("зазвичай майже не буває" if usual == 0 else "історії ще немає" if usual is None
                    else f"зазвичай ~{_whole(usual)}")
            out.append(f"{EMOJI.get(category, '•')} {escape(category)}: {_whole(spent)} · {norm}")
    out += ["", "Свій ліміт: /limit кафе 3000 · автоматичний: /limit кафе авто · вимкнути: /limit кафе 0"]
    return "\n".join(out)


def _term(p, today: date) -> str:
    dues = installment_dues(p)
    if dues is not None:
        return f" · лишилось {payments_left(p, today)} з {len(dues)}, останній {fmt_date(dues[-1])}"
    if p.category == INSTALLMENT and p.confirmed and getattr(p, "total_payments", None) is None:
        return " · ⏳ термін не задано"
    return ""


def format_recurring(payments, new_ids=frozenset(), today: date | None = None) -> str:
    today = today or date.today()
    active = [p for p in payments if p.confirmed is not False]
    unneeded = [p for p in active if getattr(p, "unneeded", False)]
    confirmed = [p for p in active if p.confirmed and p not in unneeded]
    pending = [p for p in active if p.confirmed is None and p not in unneeded]
    if not active:
        return "🔁 Регулярних списань поки не знайшов (потрібно хоча б 2 місяці однакових платежів)."

    def line(p) -> str:
        new = "🆕 " if p.id in new_ids else ""
        return (f"{new}{EMOJI.get(p.category, '•')} {escape(p.description)} — {_whole(p.amount)}, ~{p.day}-го"
                f"{_term(p, today)}")

    out = [f"🔄 <b>Регулярні списання: {len(active)}</b> · ~{_whole(sum(p.amount for p in active))}/міс"]
    if unneeded:
        out.append(f"🚫 Непотрібні: {len(unneeded)} — можлива економія ~{_whole(sum(p.amount for p in unneeded))}/міс, "
                   "якщо скасувати (бот нічого не скасовує сам)")
    if confirmed:
        out += ["", "Враховую в «можна сьогодні»:"] + [line(p) for p in confirmed]
    if pending:
        out += ["", "Схоже на регулярні — підтверди кнопками:"] + [line(p) for p in pending]
    if unneeded:
        out += ["", "🚫 Позначені непотрібними — перевір, чи скасував:"] + [line(p) for p in unneeded]
    if new_ids & {p.id for p in active}:
        out += ["", "🆕 — зʼявилось за останні 3 місяці: перевір, чи воно тобі потрібне."]
    return "\n".join(out)


def format_settings(user) -> str:
    connected = "✅ підключено" if user.mono_token_enc else "❌ не підключено (/connect)"
    return (f"⚙️ Monobank: {connected}\n"
            f"💵 Запасний день зарплати: {user.payday} (/payday N)\n"
            f"💰 Відкладати: {fmt_usd(user.savings_usd) if user.savings_usd else fmt_uah(user.savings_monthly)}"
            f"/міс. (/save 100$ або /save 5000)\n"
            f"🏢 Зарплата за текстом: {escape(user.salary_pattern or '—')} (/salary)\n"
            f"🌙 Тихі години: {user.quiet_from}:00–{user.quiet_to}:00 (/quiet 23 8)")


INFO = """ℹ️ <b>Як користуватися ботом</b>

<b>💸 Кожна покупка</b>
Після оплати карткою бот пише суму, магазин і категорію. «✏️ Змінити категорію» — виправити; «🔁 Запамʼятати» — так буде для цього магазину завжди (і для минулих покупок), «Лише цього разу» — тільки ця покупка. На перекази людям і незрозумілі покупки («Інше») бот одразу питає категорію; для Нової пошти, WayForPay тощо питає щоразу.

<b>💵 Незнайомі надходження</b>
Якщо прийшли гроші з невідомого джерела, бот питає: дохід, повернули борг, повернення за покупку чи твої гроші з іншої картки — і може запамʼятати джерело.

<b>💵 Бюджетний місяць — від зарплати до зарплати</b>
Бот сам бачить надходження від роботодавця (/salary) і чекає наступне через ~місяць. Після зарплати напиши свою суму в доларах: <b>/income 1050</b> — бюджет рахується від неї. Податки ФОП бот не враховує взагалі (їх платить бухгалтер). Поки суму не ввів — рахую від залишків на картках.

<b>☀️ /today — скільки можна сьогодні</b>
Одна цифра: скільки можна на щоденні покупки (продукти, кафе, таксі, доставка). (Залишок − обовʼязкові платежі до зарплати) ÷ дні до зарплати. Велика покупка (одяг, техніка, подарунки) зменшує залишок і розходиться на решту днів. Приходить щоранку о 09:00.

<b>📊 /overview — загальна картина</b>
Картки й банки, обовʼязкові, мета відкласти — і що лишається до зарплати. Безпечний ліміт проти звичного темпу, ризикові категорії, 🛡️ подушка (на скільки місяців вистачить вільних банок).

<b>🎯 /limit — ліміти на категорії</b>
Ліміти лише на щоденне: продукти, кафе, доставка, таксі, пальне, розваги, дрібні перекази й «Інше». Бот ставить їх сам — звичний рівень за 3 місяці, перераховує з кожною зарплатою. /limit кафе 3000 — свій ліміт, /limit кафе авто — повернути автоматичний, /limit кафе 0 — вимкнути. Великі категорії — без ліміту, лише «витрачено / зазвичай». Попередження на 50%, 80% і 100% — кожне один раз за місяць.

<b>🔁 /recurring — регулярні платежі</b>
Бот сам знаходить платежі, що повторюються щомісяця (розстрочка, комуналка, підписки). ✅ — враховувати в «можна сьогодні», ❌ — ні, 🗑 — більше не плачу.

<b>💰 /save 100$ — план відкладання</b>
Скільки відкладати щомісяця: у доларах (/save 100$, за курсом моно) або в гривнях (/save 5000). Типово — $100. Рахуються поповнення банок моно. Це мета, а не резерв: у «можна сьогодні» вона не віднімається.

<b>📈 /charts — графіки</b>
📉 Темп місяця (чи дотягнеш до зарплати), 🎯 ліміти (смужки й риска «скільки місяця минуло»), 📊 категорії порівняно зі звичним, 📈 витрати за 6 місяців. Графік лімітів також приходить із недільним розбором.

<b>📊 /report — куди пішли гроші</b>
Календарний місяць: категорії, топ магазинів, порівняння із середнім. /report 9 — за вересень.

<b>🤔 Питання після покупок</b>
Якщо покупка незвична (дорожче, ніж зазвичай; 3-й похід по продукти за день; новий магазин; пізно ввечері; ліміт майже вичерпано) — бот питає «Це було заплановано?». Відповіді йдуть у тижневий і місячний розбори. Не більше 3 питань на день, не в тихі години.

<b>🧑‍🏫 Коуч</b>
/ask чи можу я купити навушники за 3000? — бот порахує, як це вплине на бюджет, і відповість
/tips — де зекономити (відхилення за 14 днів, підписки, дрібні й нічні покупки)
/groups — 🧱 необхідне / 💚 важливе; 🗑 зайве — оцінені 👎
Щоранку — відхилення і «чи варта була покупка від 300 грн?». Щопонеділка — 💡 найкраща можливість: «Спробую» — і через 30 днів бот перевірить результат.
/week — розбір тижня (сам приходить у неділю о 20:00) з цілями на тиждень і перевіркою минулих
/analysis — розбір минулого місяця від зарплати до зарплати (сам приходить наступного ранку після зарплати)
/ai — журнал AI: що відправлено, що відповів, скільки коштувало (в AI йдуть лише підсумкові цифри)

<b>⚙️ Налаштування</b>
/settings — що зараз налаштовано
/salary acme — за яким текстом впізнавати зарплату (/salary - — вимкнути)
/payday 5 — запасний день зарплати, якщо її не видно
/quiet 23 8 — тихі години (повідомлення без звуку)
/connect — підключити Monobank заново (токен з api.monobank.ua)"""


def format_info() -> str:
    return INFO


INTENT_LABELS = {"planned": "✅ Заплановано", "impulse": "⚡ Імпульс", "needed": "🎯 Потрібно було"}


def format_intent_question(signals, description: str = "", amount: int = 0) -> str:
    reasons = "\n".join(f"• {escape(s.text)}" for s in signals)
    head = f"🤔 Незвична покупка: {escape(description)} — {_whole(abs(amount))}" if description else "🤔 Незвична покупка:"
    return f"{head}\n{reasons}\n\nЦе було заплановано?"


def format_weekly(r, past=None, goals=None, split: GroupSplit | None = None) -> str:
    lines = ["📅 <b>Тиждень у цифрах</b>", "", f"Витрачено: <b>{_whole(r.spent)}</b>"]
    if r.prev_spent:
        change = round((r.spent - r.prev_spent) * 100 / r.prev_spent)
        word = "більше" if change > 0 else "менше"
        lines[-1] += f" ({word} на {abs(change)}%, ніж тиждень тому)" if change else " (як тиждень тому)"
    if split is not None and (split.need or split.value or split.excess):
        lines.append(format_group_split(split))
    if r.limits:
        lines += ["", f"🎯 Ліміти (минуло {round(r.period_progress * 100)}% місяця):"]
        for s in r.limits:
            mark = "🔴" if s.share >= 1 else "🟠" if s.share > r.period_progress + 0.1 else "🟢"
            lines.append(f"{mark} {escape(s.category)}: {round(s.share * 100)}% "
                         f"({_whole(s.spent)} з {_whole(s.limit)})")
    if r.answered:
        lines += ["", f"⚡ Імпульсних покупок: {r.impulses} з {r.answered} на {_whole(r.impulse_amount)}"]
    if r.leak:
        lines += ["", "🕳 Найбільша протічка: " + (
            f"«{escape(r.leak.name)}» — {r.leak.count} дрібних покупок на {_whole(r.leak.amount)}"
            if r.leak.kind == "shop" else
            f"«{escape(r.leak.name)}» витрачається швидше, ніж минає місяць ({_whole(r.leak.amount)})")]
    if past:
        lines += ["", "🏁 <b>Минулого тижня</b>:"] + [f"• {escape(result_text(x))}" for x in past]
    if goals:
        lines += ["", "🎯 <b>Цілі на тиждень</b>:"] + [f"• {escape(goal_text(g))}" for g in goals]
    return "\n".join(lines)


def weekly_fallback_tip(r) -> str:
    if r.leak and r.leak.kind == "shop":
        return (f"Спробуй цього тижня закупитися наперед і обійтися без «{escape(r.leak.name)}» — "
                f"це до {_whole(r.leak.amount)} економії.")
    if r.leak:
        return f"«{escape(r.leak.name)}» обганяє план — постав собі межу на тиждень і перевіряй /limit."
    return "Тиждень у межах плану — так тримати!"


NO_TIPS = "👍 Поки не бачу явних протічок — витрати в межах звичного."


def _agent_request_summary(request: str) -> str | None:
    """Для agent_*: «питання · кроків: N · інструменти: a, b». None, якщо JSON зіпсований."""
    import json
    try:
        data = json.loads(request)
        steps = data["steps"]
        tools = [str(step["tool"]) for step in steps]
        question = str(data.get("input", ""))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    names = ", ".join(dict.fromkeys(tools))
    line = f"кроків: {len(tools)}" + (f" · інструменти: {names}" if names else "")
    return f"{question[:150]} · {line}" if question else line


def format_ai_log(logs, count: int, cost_micro: int, tz) -> str:
    from datetime import datetime as _dt
    lines = [f"🤖 <b>AI за 30 днів</b>: {count} запитів, ~${cost_micro / 1_000_000:.4f}", ""]
    for log in logs:
        when = _dt.fromtimestamp(log.created_at, tz).strftime("%d.%m %H:%M")
        status = "✅" if log.ok else "❌"
        price = (f"${log.cost_micro_usd / 1_000_000:.4f}" if log.cost_micro_usd or not log.ok
                 else "ціна невідома")
        lines.append(f"{status} {when} · {log.purpose} · {log.tokens_in}+{log.tokens_out} ток. · {price}")
        summary = _agent_request_summary(log.request) if log.purpose.startswith("agent_") else None
        lines.append(f"   ➡️ {escape(summary if summary is not None else log.request[:300])}")
        lines.append(f"   ⬅️ {escape((log.response or '')[:300])}")
    if not logs:
        lines.append("Запитів ще не було.")
    return "\n".join(lines)


def format_income_question(tx: Transaction) -> str:
    return f"💵 <b>+{fmt_uah(tx.amount)}</b> · {escape(tx.description)}\nЩо це за гроші?"


def format_connect_greeting(name: str) -> str:
    return f"✅ Привіт, {escape(name or '')}! Обери картки, які відстежувати:"


ALERT_LIMIT = 200  # Telegram обрізає/відхиляє довші спливаючі повідомлення


def format_rule_saved(description: str, category: str, changed: int) -> str:
    tail = f"» → {category} (оновлено {changed})"
    room = ALERT_LIMIT - len("Готово: «") - len(tail)
    desc = description if len(description) <= room else description[:max(0, room - 1)] + "…"
    return f"Готово: «{desc}{tail}"


def format_analysis(f: dict) -> str:
    uah = lambda grn: fmt_uah(grn * 100)  # noqa: E731
    lines = [f"📆 <b>Місячний розбір {f['період']}</b>", "", f"Витрачено: <b>{uah(f['витрачено_грн'])}</b>"]
    if f.get("зарплата_грн"):
        lines.append(f"💵 Із зарплати {uah(f['зарплата_грн'])} лишилось {uah(f['залишилось_із_зарплати_грн'])}")
    if f.get("план_відкладання_грн"):
        mark = "✅" if f.get("план_відкладання_виконано") else "❌"
        lines.append(f"💰 Відкладено {uah(f['відкладено_грн'])} з {uah(f['план_відкладання_грн'])} {mark}")
    if f.get("ліміти"):
        kept = sum(1 for l in f["ліміти"] if l["дотримано"])
        lines.append(f"🎯 Ліміти дотримано: {kept} з {len(f['ліміти'])} (за нинішніми лімітами)")
        over = sorted((l for l in f["ліміти"] if not l["дотримано"]), key=lambda l: -l["різниця_грн"])[:3]
        lines += [f"   • {escape(l['категорія'])}: {uah(l['витрачено_грн'])} при ліміті {uah(l['ліміт_грн'])}"
                  for l in over]
    groups = f.get("групи_витрат")
    if groups:
        lines.append(format_group_split(GroupSplit(groups["необхідне_грн"] * 100, groups["важливе_грн"] * 100,
                                                   groups["зайве_грн"] * 100)))
    goals = f.get("тижневі_цілі") or {}
    if goals.get("поставлено"):
        lines.append(f"🏁 Тижневих цілей виконано: {goals['виконано']} з {goals['поставлено']}")
    if f.get("приховане_зростання"):
        lines += ["", "🔬 <b>Приховане зростання</b>"] + [f"• {escape(x['опис'])}" for x in f["приховане_зростання"]]
    lines += _results_lines(f.get("результати"), uah)
    tried = f.get("перевірені_спроби")
    if tried:
        lines.append(f"✅ Перевірені спроби: {tried['перевірено']}, спрацювало {tried['спрацювало']} — "
                     f"~{uah(tried['грн_на_місяць'])}/міс (порівняно зі звичним)")
    return "\n".join(lines)


def _results_lines(r: dict | None, uah) -> list[str]:
    if not r:
        return []
    lines = ["", "📈 <b>Результат за місяць</b> (порівняння зі звичним — не все тут заслуга бота)"]
    for p in r["пункти"]:
        d = p["зміна_грн"]
        lines.append(f"• {escape(p['що'])}: {uah(p['витрачено_грн'])} замість ~{uah(p['звично_грн'])} "
                     f"({'−' if d < 0 else '+'}{uah(abs(d))}) — {p['звідки']}")
    saved, before = r["відкладено_грн"], r["відкладено_місяцем_раніше_грн"]
    if saved or before:
        diff = saved - before
        tail = ("стільки ж, скільки місяцем раніше" if not diff
                else f"на {uah(abs(diff))} {'більше' if diff > 0 else 'менше'}, ніж місяцем раніше")
        lines.append(f"💰 Відкладено {uah(saved)} — {tail}")
    if r.get("найкраще"):
        lines.append(f"Найкраще спрацювало: «{escape(r['найкраще'])}».")
    return lines


def format_own_transfer_question(tx: Transaction) -> str:
    return (f"🔄 <b>{fmt_uah(abs(tx.amount))}</b> · {escape(tx.description)}\n"
            "Це переказ на твою картку поза ботом. На що ці гроші?")


def format_group_split(s: GroupSplit) -> str:
    parts = [f"🧱 Необхідне {_whole(s.need)}", f"💚 Важливе {_whole(s.value)}"]
    if s.excess:
        parts.append(f"🗑 Зайве {_whole(s.excess)}")
    return " · ".join(parts)


def group_facts(s: GroupSplit) -> dict:
    return {"необхідне_грн": s.need // 100, "важливе_грн": s.value // 100, "зайве_грн": s.excess // 100}


def format_anomaly(a: Anomaly) -> str:
    where = (f"{EMOJI.get(a.category, '•')} {escape(a.category)}" if a.kind == "category"
             else f"«{escape(a.name)}» ({escape(a.category)})")
    tail = f"Якщо так і далі — за місяць це ~{_whole(a.month_extra)} понад звичне."
    if a.top_shop:
        tail = f"Переважно «{escape(a.top_shop)}». {tail}"
    return (f"🔎 <b>Знайшов відхилення</b>: {where}\n"
            f"За 14 днів — {_whole(a.current)}, звично ~{_whole(a.usual)} (+{a.growth_pct}%).\n{tail}")


def format_worth_question(tx: TxRow, tz: tzinfo) -> str:
    when = fmt_date(datetime.fromtimestamp(tx.time, tz).date())
    return f"🤔 {escape(tx.description)} — {_whole(-tx.amount)} ({when})\nПокупка була варта своїх грошей?"


WORTH_LABELS = {"yes": "👍 варта", "no": "👎 не варта"}


def format_groups() -> str:
    return ("🧭 <b>Групи витрат</b>\n"
            f"{GROUP_LABELS['need']} — без цього ніяк. {GROUP_LABELS['value']} — те, що робить життя кращим. "
            "🗑 Зайве — покупки, які ти сам оцінив 👎.\n"
            "Коуч не радить різати необхідне — лише здешевлювати. Натисни на категорію, щоб перенести її.")


VERDICT_LABELS = {
    YES: "✅ можна",
    YES_BUT: "🟡 можна, але у звичному темпі до зарплати не вистачить",
    SAVINGS: "🟠 можна, але відкласти за планом уже не вийде повністю",
    NO: "🔴 до зарплати не вистачить",
}


def verdict_label(v: Verdict) -> str:
    return VERDICT_LABELS[v.level]


def recommendation(v: Verdict) -> str:
    payday = fmt_date(v.payday)
    if v.level == YES:
        return "Купуй спокійно."
    if v.level == YES_BUT:
        return f"Якщо не термінова — краще після зарплати (~{payday})."
    if v.level == SAVINGS:
        return f"Якщо не термінова — краще після зарплати (~{payday}), щоб відкласти за планом."
    return f"До зарплати не вийде — краще після ~{payday}."


def format_verdict(v: Verdict) -> str:
    lines = [f"🧮 <b>Покупка за {_whole(v.amount)}</b>", f"Вердикт: <b>{verdict_label(v)}</b>"]
    if v.fits_today:
        lines.append("• Вкладається в сьогоднішній бюджет")
    if v.free_after >= 0:
        lines += [f"• На щодень: {_whole(v.per_day_now)} → {_whole(v.per_day_after)}/день ({v.days} дн.)",
                  f"• До зарплати лишиться вільних: {_whole(v.free_after)}"]
    else:
        lines.append(f"• Вільних до зарплати лише: {_whole(max(0, v.free_now))}")
    if v.overshoot_after is not None:
        if v.overshoot_after > 0:
            before = ("покупка цього не змінює" if v.overshoot_after == v.overshoot_now
                      else f"без покупки — {_whole(v.overshoot_now)}" if v.overshoot_now > 0
                      else "без покупки вкладаєшся")
            lines.append(f"• У звичному темпі на щодень перевищиш на ~{_whole(v.overshoot_after)} ({before})")
        else:
            lines.append(f"• У звичному темпі лишиться запас ~{_whole(-v.overshoot_after)}")
    if v.from_savings and v.savings_pct_after is not None:
        lines.append(f"• Відкласти: мету виконаєш на {v.savings_pct_after}% замість {v.savings_pct_now}%")
    if v.jars:
        lines.append(f"• У банках: {_whole(v.jars)} — у розрахунок не входить")
    lines.append(f"💡 {recommendation(v)}")
    return "\n".join(lines)


def format_price_range(p: PriceRange) -> str:
    if p.maximum <= 0:
        return (f"🧮 <b>Скільки віддати за покупку</b>\nДо зарплати вільних грошей на покупку немає — "
                f"краще після ~{fmt_date(p.payday)}")
    lines = ["🧮 <b>Скільки віддати за покупку</b>"]
    if p.comfort:
        lines.append(f"• Комфортно: до <b>{_whole(p.comfort)}</b> — лишиться і на звичне щоденне, і відкласти")
    if p.maximum > p.comfort:
        lines.append(f"• Максимум: <b>{_whole(p.maximum)}</b> — тоді на щодень {_whole(p.per_day_at_max)}/день "
                     f"(зараз {_whole(p.per_day_now)})")
    if len(p.steps) > 1:
        lines.append("• " + " · ".join(f"{_whole(price)} → {_whole(day)}/день" for price, day in p.steps))
    if p.daily_short:
        lines.append(f"⚠️ На щодень уже бракує ~{_whole(p.daily_short)} до звичного темпу — "
                     f"велику покупку краще відкласти")
    lines.append(f"💡 Знайшов конкретну річ — спитай з ціною: /ask взуття за {_num(p.comfort or p.maximum)}")
    return "\n".join(lines)


def format_cushion(c) -> str:
    lines = ["🛡️ <b>Фінансова подушка</b>"]
    if c.months is None:
        return "\n".join(lines + [f"Резерв: {_whole(c.reserve)} · необхідних витрат не видно — перевір /groups"])
    months = f"{c.months:g}"
    lines.append(f"Резерв: {_whole(c.reserve)} · необхідні витрати ~{_whole(c.monthly_need)}/міс "
                 f"→ вистачить на {months} міс.")
    if c.next_target is None:
        lines.append("✅ Подушка на 6 місяців — так тримати")
    else:
        rest = [m for m in (1, 3, 6) if m > c.next_months]
        tail = f", далі — {' і '.join(map(str, rest))} місяців" if rest else ""
        lines.append(f"Наступна ціль: {_whole(c.next_target)} ({c.next_months} міс.){tail}")
    return "\n".join(lines)


def _advice_head(lead) -> str:
    facts = lead.facts
    if isinstance(facts.get("за_14_днів_грн"), int) and isinstance(facts.get("звично_грн"), int):
        grow = f"+{fmt_uah((facts['за_14_днів_грн'] - facts['звично_грн']) * 100)} за 2 тижні"
    else:   # зсув структури рахується на місяць
        grow = f"+{_whole(lead.amount)}/міс"
    return f"{EMOJI.get(lead.category, '💡')} {escape(lead.name)}: {grow}"


def format_advice(a) -> str:
    """Порада: «причина → дія → економія»; без причини — шаблон «повернешся до звичного»."""
    head = _advice_head(a.lead)
    if a.cause is None or a.action is None:
        return f"{head}\nПовернешся до звичного — збережеш ~{_whole(a.saving)}/міс."
    return (f"{head}\nПричина: {escape(a.cause.rstrip(' .'))}.\n"
            f"Дія: {escape(a.action.rstrip(' .'))} — мінус ~{_whole(a.saving)}/міс.")


def format_opportunity(o) -> str:
    """Можливість, що не є зачіпкою (відкладати більше, непотрібна підписка), — шаблоном."""
    return f"💡 {escape(o.text)}\nПотенційно: ~{_whole(o.amount)}/міс · Зусилля: {EFFORT_LABELS[o.effort]}"


def format_track_status(trying, verified, tz: tzinfo) -> str:
    lines = []
    for t in trying:
        started = datetime.fromtimestamp(t.started_at, tz).date()
        check = datetime.fromtimestamp(t.started_at + 30 * 86_400, tz).date()
        lines.append(f"💪 Пробуєш: «{escape(t.label)}» (з {started:%d.%m}, перевірю {check:%d.%m})")
    good = [t for t in verified if (t.result or 0) > 0]
    if verified:
        lines.append(f"✅ Перевірено: {len(verified)}, з них спрацювало {len(good)} — ~{_whole(sum(t.result for t in good))}/міс "
                     "(порівняння зі звичним — не лише заслуга бота)")
    return "\n".join(lines)


def format_verified(track, result: int, note: str) -> str:
    lines = [f"✅ <b>Перевірив результат</b>: «{escape(track.label)}»", f"{escape(note)}."]
    if result > 0:
        lines.append(f"Це ~{_whole(result)}/міс краще за звичне — так тримати!")
    elif result == 0:
        lines.append("Цього разу без змін.")
    elif track.target_kind == "savings":
        lines.append(f"Цього разу не вийшло: відкладено на ~{_whole(-result)} менше, ніж місяцем раніше. "
                     "Можна спробувати ще.")
    else:
        lines.append(f"Цього разу не вийшло: на ~{_whole(-result)} більше за звичне. Можна спробувати ще.")
    lines.append("(порівняння зі звичним — не все тут заслуга бота)")
    return "\n".join(lines)


def format_installment_question(tx: Transaction) -> str:
    return (f"💳 Розстрочка «{escape(tx.description)}» — {_whole(-tx.amount)}.\n"
            "На скільки платежів вона всього? Цей рахую першим.")


def format_remaining_question(p) -> str:
    return (f"💳 «{escape(p.description)}» — {_whole(p.amount)}/міс.\n"
            "Скільки платежів ще попереду (сплачені не рахуй)?")


def format_installment_other() -> str:
    return "Напиши числом, скільки платежів (від 1 до 60). Передумав — /cancel"


def format_installment_set(p) -> str:
    dues = installment_dues(p)
    if dues is None:
        return f"✅ Рахую «{escape(p.description)}» щомісяця без терміну — {_whole(p.amount)}, ~{p.day}-го."
    return (f"✅ «{escape(p.description)}»: {len(dues)} {plural(len(dues), ('платіж', 'платежі', 'платежів'))} "
            f"по {_whole(p.amount)}, останній {fmt_date(dues[-1])}.\n"
            "Резервую їх у «можна сьогодні» до кінця, а коли виплатиш — скажу.")


def format_installment_done(p) -> str:
    return (f"🎉 Розстрочку «{escape(p.description)}» виплачено!\n"
            f"{_whole(p.amount)}/міс тепер вільні — частину можна відкладати: /save")
