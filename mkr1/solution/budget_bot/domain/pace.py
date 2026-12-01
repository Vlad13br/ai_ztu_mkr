"""Загальний темп: гроші на життя йдуть швидше, ніж минає період."""
from collections.abc import Collection

PACE_THRESHOLDS = (50, 75, 90)


def pace_threshold(spent: int, pool: int, day_no: int, total_days: int, sent: Collection[int] = ()) -> int | None:
    """Найбільший пройдений поріг, якщо частка витраченого більша за частку минулого періоду і про нього
    ще не казали; інакше None. spent/pool — коп., day_no — номер дня з 1."""
    if pool <= 0 or total_days <= 0:
        return None
    crossed = [t for t in PACE_THRESHOLDS if spent * 100 >= pool * t]
    if not crossed or crossed[-1] in sent:
        return None
    if spent * total_days <= pool * min(day_no, total_days):   # spent/pool ≤ day/total — у темпі
        return None
    return crossed[-1]


def crossed_upto(threshold: int) -> list[int]:
    """Пороги, які закриває сигнал: пізніше «50%» після «75%» не потрібне."""
    return [t for t in PACE_THRESHOLDS if t <= threshold]
