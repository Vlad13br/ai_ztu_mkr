"""«Результат за місяць»: як змінилось те, на що коуч звертав увагу, — порівняно зі звичним."""
from collections.abc import Mapping, Sequence

from budget_bot.domain.analytics import TxRow
from budget_bot.domain.anomalies import shop_key
from budget_bot.domain.categories import is_excluded
from budget_bot.domain.forecast import saved_amount
from budget_bot.domain.tracking import covered_monthly

WEEKLY_GOAL, ANOMALY, LIMIT = "тижнева ціль", "було відхилення", "ліміт"
CHUNK_DAYS = 30
MIN_CHANGE = 10_000    # зміни менші за 100 грн — шум
MAX_EACH_SIDE = 3      # до 3 найкращих і 3 найгірших — без простирадла з усіх лімітів


def focus_items(coach_goals: Sequence[tuple[str, str]], anomaly_keys: Sequence[str],
                limits: Mapping[str, int]) -> list[tuple[str, str, str]]:
    """(вид, назва, звідки) без повторів; пріоритет: тижнева ціль → відхилення → ліміт."""
    items: dict[tuple[str, str], str] = {}
    for kind, name in coach_goals:
        items.setdefault(("shop" if kind == "shop_visits" else "category", name), WEEKLY_GOAL)
    for key in anomaly_keys:
        # anomaly:<вид>:<назва>:<дата> — у назві магазину теж може бути двокрапка
        kind, _, name = key.removeprefix("anomaly:").rsplit(":", 1)[0].partition(":")
        if kind in ("category", "shop") and name:
            items.setdefault((kind, name), ANOMALY)
    for category in limits:
        items.setdefault(("category", category), LIMIT)
    return [(kind, name, source) for (kind, name), source in items.items()]


def _spent(rows: Sequence[TxRow], kind: str, name: str) -> int:
    key = shop_key(name) if kind == "shop" else None
    return max(0, -sum(r.amount for r in rows if not is_excluded(r.category)
                       and (r.category == name if key is None else shop_key(r.description) == key)))


def month_results(items: Sequence[tuple[str, str, str]], rows: Sequence[TxRow], history: Sequence[TxRow],
                  start_ts: int, period_days: int) -> dict | None:
    """history — 90 днів перед місяцем: звичне = медіана трьох 30-денних відрізків × днів місяця / 30."""
    chunks = [[r for r in history if start_ts - (i + 1) * CHUNK_DAYS * 86_400 <= r.time
               < start_ts - i * CHUNK_DAYS * 86_400] for i in range(3)]
    points = []
    for kind, name, source in items:
        spent = _spent(rows, kind, name)
        monthly = covered_monthly(history, start_ts, lambda c, k=kind, n=name: _spent(c, k, n))
        if monthly is None:
            continue   # звичного не знаємо — не порівнюємо з нулем
        usual = int(monthly * period_days / CHUNK_DAYS)
        if abs(spent - usual) >= MIN_CHANGE:
            points.append({"що": name, "звідки": source, "витрачено_грн": spent // 100,
                           "звично_грн": usual // 100, "зміна_грн": (spent - usual) // 100})
    points.sort(key=lambda p: p["зміна_грн"])
    better = [p for p in points if p["зміна_грн"] < 0][:MAX_EACH_SIDE]
    worse = [p for p in points if p["зміна_грн"] > 0][-MAX_EACH_SIDE:]
    points = better + worse
    saved, saved_before = saved_amount(rows), saved_amount(chunks[0])
    if not points and not saved and not saved_before:
        return None
    result = {"пункти": points, "відкладено_грн": saved // 100, "відкладено_місяцем_раніше_грн": saved_before // 100}
    if points and points[0]["зміна_грн"] < 0:
        result["найкраще"] = points[0]["що"]
    return result
