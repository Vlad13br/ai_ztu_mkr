"""«До»: ручне ведення витрат у Money Manager проти реальних операцій Monobank за той самий період.

    python -m eval.compare_manual --backup data/<файл>.mmbackup --db budget.db [--seconds-per-entry 25]

Бекап .mmbackup — zip з MyFinance.db; розпаковується в тимчасову папку, оригінали відкриваються лише на читання.
Друкує тільки агреговані цифри (без описів і окремих сум) — придатно для evidence/ у звіті.
"""
import argparse
import sqlite3
import tempfile
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Kyiv")
DAYS_TOLERANCE = 2


@dataclass(frozen=True)
class Manual:
    day: date
    entered: datetime
    kop: int


@dataclass(frozen=True)
class Bank:
    day: date
    kop: int
    category: str


def read_manual(mm_db: Path) -> list[Manual]:
    with sqlite3.connect(f"file:{mm_db}?mode=ro", uri=True) as c:
        rows = c.execute('select date, created, amountInDefaultCurrency from "transaction" '
                         'where type = "Expense" and not isRemoved').fetchall()
    return [Manual(date.fromisoformat(d), datetime.fromisoformat(cr.replace("Z", "+00:00")).astimezone(TZ), int(a))
            for d, cr, a in rows]


def read_bank(bot_db: Path, start: date, end: date) -> list[Bank]:
    ts0 = int(datetime.combine(start, datetime.min.time(), TZ).timestamp())
    ts1 = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), TZ).timestamp())
    with sqlite3.connect(f"file:{bot_db}?mode=ro", uri=True) as c:
        rows = c.execute("""select t.time, t.amount, t.category from transactions t join accounts a on a.id = t.account_id
                            where t.time >= ? and t.time < ? and t.amount < 0 and not t.excluded and a.kind = 'card'""",
                         (ts0, ts1)).fetchall()
    return [Bank(datetime.fromtimestamp(t, TZ).date(), -a, cat) for t, a, cat in rows]


def match(bank: list[Bank], manual: list[Manual], tolerance) -> tuple[int, list[Bank]]:
    """Кожен ручний запис — щонайбільше одна пара; tolerance(сума_коп) → допустима різниця в коп."""
    used: set[int] = set()
    missed = []
    for b in sorted(bank, key=lambda x: (x.day, x.kop)):
        hit = next((i for i, m in enumerate(manual) if i not in used and abs((m.day - b.day).days) <= DAYS_TOLERANCE
                    and abs(m.kop - b.kop) <= tolerance(b.kop)), None)
        if hit is None:
            missed.append(b)
        else:
            used.add(hit)
    return len(bank) - len(missed), missed


def _uah(kop: int) -> str:
    return f"{kop / 100:,.0f}".replace(",", " ")


INDEX_BASE = 100_000  # умовні гривні: сума Monobank за період, від якої рахується ручна


def report(manual: list[Manual], bank: list[Bank], seconds_per_entry: float, real_sums: bool = False) -> str:
    """real_sums=False (за замовчуванням) замінює справжні суми умовними: Monobank = 100 000, ручна в тій же пропорції."""
    start, end = min(m.day for m in manual), max(m.day for m in manual)
    days = (end - start).days + 1
    exact, missed = match(bank, manual, lambda kop: 100)
    loose, loose_missed = match(bank, manual, lambda kop: max(1000, kop * 0.05))
    lag = Counter((m.entered.date() - m.day).days for m in manual)
    sessions = Counter(m.entered.date() for m in manual)
    batches = [n for n in sessions.values() if n >= 3]
    weekly_m, weekly_b = defaultdict(int), defaultdict(int)
    for m in manual:
        weekly_m[m.day.isocalendar()[:2]] += m.kop
    for b in bank:
        weekly_b[b.day.isocalendar()[:2]] += b.kop
    diffs = sorted(abs(weekly_m[w] - weekly_b[w]) / max(weekly_b[w], 1) for w in set(weekly_m) | set(weekly_b))
    missed_cat = Counter(b.category for b in missed)
    minutes = len(manual) * seconds_per_entry / 60
    pct = lambda a, b: f"{a / b:.0%}" if b else "—"  # noqa: E731
    total_m, total_b = sum(m.kop for m in manual), sum(b.kop for b in bank)
    if real_sums:
        sum_row = f"| Сума, грн | {_uah(total_m)} | {_uah(total_b)} |"
    else:
        sum_row = (f"| Сума, умовні грн¹ | {_uah(round(total_m / max(total_b, 1) * INDEX_BASE * 100))} "
                   f"| {_uah(INDEX_BASE * 100)} |")
    lines = [
        f"## «До»: ручне ведення ({start:%d.%m.%Y}–{end:%d.%m.%Y}, {days} дн.) проти Monobank", "",
        "| Показник | Вручну | Monobank |", "|---|---|---|",
        f"| Витрат | {len(manual)} ({len(manual) / days * 7:.1f}/тиж.) | {len(bank)} ({len(bank) / days * 7:.1f}/тиж.) |",
        sum_row,
        f"| Суми кратні 10 грн | {pct(sum(m.kop % 1000 == 0 for m in manual), len(manual))} | "
        f"{pct(sum(b.kop % 1000 == 0 for b in bank), len(bank))} |",
        f"| Суми з копійками | {pct(sum(m.kop % 100 != 0 for m in manual), len(manual))} | "
        f"{pct(sum(b.kop % 100 != 0 for b in bank), len(bank))} |",
        "",
        f"- Покупок Monobank з точним ручним записом (±1 грн, ±{DAYS_TOLERANCE} дні): **{exact} з {len(bank)} "
        f"({pct(exact, len(bank))})**; з допуском ±5%/±10 грн: {loose} ({pct(loose, len(bank))}).",
        f"- Не знайдено в ручних записах навіть приблизно: {len(loose_missed)} ({pct(len(loose_missed), len(bank))}).",
        "- Без точного запису найчастіше: " + ", ".join(f"{c} — {n}" for c, n in missed_cat.most_common(4)) + ".",
        f"- Розбіжність сум за тиждень: медіана {diffs[len(diffs) // 2]:.0%}, максимум {diffs[-1]:.0%}.",
        f"- Внесено того ж дня: {pct(lag.get(0, 0), len(manual))}; найпізніше — через {max(lag)} дн.",
        f"- Днів, коли вносив «пакетом» ≥3 записи: {len(batches)} (разом {sum(batches)} записів).",
        f"- Час на внесення (≈{seconds_per_entry:g} с на запис): ≈{minutes:.0f} хв за період, "
        f"≈{minutes / days * 7:.1f} хв/тиж. Аналізу витрат не було.",
    ]
    if not real_sums:
        lines += ["", f"¹ Справжні суми приховано: сума Monobank за період прийнята за {_uah(INDEX_BASE * 100)}, "
                      "ручна перерахована в тій самій пропорції. Кількості, відсотки й співвідношення справжні."]
    return "\n".join(lines) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--backup", required=True, type=Path, help="файл .mmbackup з Money Manager")
    p.add_argument("--db", required=True, type=Path, help="база бота з операціями Monobank")
    p.add_argument("--seconds-per-entry", type=float, default=25)
    p.add_argument("--real-sums", action="store_true", help="показати справжні суми (не для публікації)")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(args.backup) as z:
            z.extract("MyFinance.db", tmp)
        manual = read_manual(Path(tmp) / "MyFinance.db")
    if not manual:
        raise SystemExit("у бекапі немає витрат")
    start, end = min(m.day for m in manual), max(m.day for m in manual)
    print(report(manual, read_bank(args.db, start, end), args.seconds_per_entry, args.real_sums))


if __name__ == "__main__":
    main()
