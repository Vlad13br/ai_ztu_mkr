"""Картинки для /charts: на вході вже пораховані дані, на виході — PNG."""
import io
from datetime import timedelta

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from budget_bot.domain.chart_data import PaceChart  # noqa: E402

GREEN, ORANGE, RED, GREY, BLUE = "#2e9e5b", "#f0a020", "#d64545", "#9aa3ad", "#3b7dd8"
PALETTE = ["#3b7dd8", "#f0a020", "#2e9e5b", "#d64545", "#8e5bd6", "#9aa3ad"]
_uah = FuncFormatter(lambda v, _: f"{v:,.0f}".replace(",", " "))


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png", dpi=120)
    plt.close(fig)
    return buf.getvalue()


def _empty(title: str, note: str) -> bytes:
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.set_title(title)
    ax.text(0.5, 0.5, note, ha="center", va="center", fontsize=13, color=GREY, transform=ax.transAxes)
    ax.axis("off")
    return _png(fig)


def render_pace(c: PaceChart) -> bytes:
    fig, ax = plt.subplots(figsize=(8, 5))
    days = [d for d, _ in c.series]
    actual = [v / 100 for _, v in c.series]
    ax.plot(days, actual, color=BLUE, linewidth=2.5, label="Витрачено")
    ax.plot([c.start, c.next_payday], [0, c.plan_end / 100], color=GREEN, linestyle="--", label="Рівний темп")
    ax.axhline(c.plan_end / 100, color=GREY, linewidth=1)
    ax.text(c.next_payday, c.plan_end / 100, "вільні гроші до зарплати ", ha="right", va="bottom",
            color=GREY, fontsize=9)
    if c.series and c.pace:
        left = (c.next_payday - c.today).days
        ax.plot([c.today, c.today + timedelta(days=left)], [actual[-1], actual[-1] + c.pace / 100 * left],
                color=RED if c.run_out else ORANGE, linestyle=":", linewidth=2, label="Якщо так і далі")
    if c.run_out:
        ax.axvline(c.run_out, color=RED, linewidth=1)
        ax.text(c.run_out, 0, f" гроші закінчаться ~{c.run_out:%d.%m}", color=RED, rotation=90,
                va="bottom", fontsize=9)
    ax.axvline(c.next_payday, color=GREEN, linewidth=1)
    ax.set_title("Темп витрат до зарплати (без обовʼязкових платежів і відкладання)")
    ax.yaxis.set_major_formatter(_uah)
    ax.set_ylabel("грн")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
    ax.legend(loc="lower right")
    ax.grid(alpha=0.3)
    return _png(fig)


def render_limits(bars: list[tuple[str, int, int]], progress: float) -> bytes:
    if not bars:
        return _empty("Ліміти", "Лімітів ще немає — постав: /limit кафе 2000")
    fig, ax = plt.subplots(figsize=(8, 0.6 * len(bars) + 1.5))
    names = [b[0] for b in bars][::-1]
    shares = [b[1] / b[2] * 100 for b in bars][::-1]
    colors = [RED if s >= 100 else ORANGE if s > progress * 100 + 10 else GREEN for s in shares]
    ax.barh(names, [min(s, 130) for s in shares], color=colors)
    for y, (s, (_, spent, limit)) in enumerate(zip(shares, bars[::-1])):
        ax.text(min(s, 130) + 1, y, f"{s:.0f}% · {spent // 100:,} з {limit // 100:,}".replace(",", " "),
                va="center", fontsize=9)
    ax.axvline(progress * 100, color=GREY, linestyle="--")
    ax.text(progress * 100, len(bars) - 0.4, f" минуло {progress * 100:.0f}% місяця", color=GREY, fontsize=9)
    ax.set_xlim(0, 160)
    ax.set_xlabel("% ліміту")
    ax.set_title("Ліміти на цей місяць")
    return _png(fig)


def render_categories(bars: list[tuple[str, int, int]], title: str) -> bytes:
    if not bars:
        return _empty(title, "За цей місяць витрат ще немає")
    fig, ax = plt.subplots(figsize=(8, 0.65 * len(bars) + 1.5))
    names = [b[0] for b in bars][::-1]
    y = range(len(names))
    ax.barh([i + 0.2 for i in y], [b[1] / 100 for b in bars][::-1], height=0.4, color=BLUE, label="Цей місяць")
    ax.barh([i - 0.2 for i in y], [b[2] / 100 for b in bars][::-1], height=0.4, color=GREY,
            label="Зазвичай за стільки ж днів")
    ax.set_yticks(list(y), names)
    ax.xaxis.set_major_formatter(_uah)
    ax.set_xlabel("грн")
    ax.set_title(title)
    ax.legend(loc="lower right")
    ax.grid(axis="x", alpha=0.3)
    return _png(fig)


def render_months(labels: list[str], categories: list[str], matrix: list[list[int]]) -> bytes:
    if not labels or not categories:
        return _empty("Витрати по місяцях", "Даних ще немає")
    fig, ax = plt.subplots(figsize=(8, 5))
    bottom = [0.0] * len(labels)
    for i, (name, values) in enumerate(zip(categories, matrix)):
        vals = [v / 100 for v in values]
        ax.bar(labels, vals, bottom=bottom, color=PALETTE[i % len(PALETTE)], label=name)
        bottom = [b + v for b, v in zip(bottom, vals)]
    for x, total in enumerate(bottom):
        ax.text(x, total, f"{total:,.0f}".replace(",", " "), ha="center", va="bottom", fontsize=9)
    ax.yaxis.set_major_formatter(_uah)
    ax.set_ylabel("грн")
    ax.set_title("Витрати по місяцях")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(axis="y", alpha=0.3)
    return _png(fig)
