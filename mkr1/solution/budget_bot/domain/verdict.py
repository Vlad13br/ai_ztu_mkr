"""«Чи можу я це собі дозволити?» — вердикт за чіткими правилами; AI лише пояснює."""
from dataclasses import dataclass
from datetime import date

YES, YES_BUT, SAVINGS, NO = "yes", "yes_but", "savings", "no"


@dataclass(frozen=True)
class Verdict:
    level: str
    amount: int
    per_day_now: int
    per_day_after: int
    days: int
    free_now: int                 # вільно до зарплати до покупки
    free_after: int               # і після (може бути < 0)
    overshoot_now: int | None     # перевищення у звичному темпі (None — прогнозу немає)
    overshoot_after: int | None
    from_savings: int             # скільки покупка забирає з мети відкласти
    savings_pct_now: int | None   # на скільки % виконаєш мету (None — мети немає)
    savings_pct_after: int | None
    payday: date
    jars: int                     # гроші в банках — у розрахунок не входять
    fits_today: bool = False      # вкладається в сьогоднішній бюджет — дрібниця, звичний темп не чіпаємо


def _per_day_after(snap, price: int) -> int:
    return max(0, (snap.free_pool - price) // max(1, snap.days_left))


def _savings_pct(snap, free: int) -> int:
    """Скільки % мети вийде відкласти, якщо до зарплати лишиться free вільних."""
    return min(100, (snap.saved + min(snap.savings_left, max(0, free))) * 100 // snap.savings_monthly)


def purchase_verdict(snap, amount: int) -> Verdict:
    free_now = snap.free_pool - snap.spent_today
    free_after = free_now - amount
    fits_today = 0 < amount <= snap.left_today
    from_savings = min(snap.savings_left, max(0, free_now)) - min(snap.savings_left, max(0, free_after))
    overshoot_now = snap.habit.overshoot if snap.habit is not None else None
    overshoot_after = overshoot_now + amount if overshoot_now is not None else None
    pct_now = pct_after = None
    if snap.savings_monthly:
        pct_now, pct_after = _savings_pct(snap, free_now), _savings_pct(snap, free_after)

    if free_after < 0:
        level = NO
    elif fits_today:
        level = YES   # дрібниця в межах сьогоднішнього бюджету — «можна», навіть якщо темп уже вище звичного
    elif overshoot_after is not None and overshoot_after > 0:
        level = YES_BUT   # у звичному темпі до зарплати не вистачить — важливіше за мету відкласти
    elif free_after < snap.savings_left:
        level = SAVINGS   # вистачає, але мету відкласти повністю вже не виконаєш
    else:
        level = YES
    return Verdict(level, amount, max(0, snap.per_day), _per_day_after(snap, amount), snap.days_left,
                   free_now, free_after, overshoot_now, overshoot_after, from_savings, pct_now, pct_after,
                   snap.period.next_payday, snap.jars_total, fits_today)


MIN_DAILY_SHARE = 0.8   # дорожча покупка можлива, але щоденне не нижче 80% звичного
PRICE_STEP = 50_000     # сходинки цін — по 500 грн


@dataclass(frozen=True)
class PriceRange:
    comfort: int                          # лишаються і звичне щоденне, і мета відкласти
    maximum: int                          # щоденне впаде до ~80% звичного (не більше вільних грошей)
    steps: tuple[tuple[int, int], ...]    # (ціна, бюджет на день після)
    per_day_now: int
    per_day_at_max: int
    days: int
    payday: date
    daily_short: int = 0                  # на щодень уже бракує до звичного темпу


def price_range(snap) -> PriceRange:
    """«За скільки шукати?» — межі ціни для однієї покупки, яка не влазить у сьогоднішній ліміт."""
    free_now = max(0, snap.free_pool - snap.spent_today)
    # звичне щоденне (need) уже містить увесь сьогоднішній день — тож від пулу з поверненими сьогоднішніми
    need = snap.habit.projected if snap.habit is not None else 0
    short = max(0, snap.habit.overshoot) if snap.habit is not None else 0   # щоденне вже не вкладається
    comfort = min(free_now, max(0, snap.free_pool - need - snap.savings_left)) // 10_000 * 10_000
    maximum = max(comfort, min(free_now, max(0, snap.free_pool - round(need * MIN_DAILY_SHARE))) // 10_000 * 10_000)

    prices = [comfort]
    if maximum - comfort >= 2 * PRICE_STEP:
        mid = (comfort + maximum) // 2 // PRICE_STEP * PRICE_STEP
        if comfort < mid < maximum:
            prices.append(mid)
    if maximum > comfort:
        prices.append(maximum)
    steps = tuple((p, _per_day_after(snap, p)) for p in prices if p > 0)
    return PriceRange(comfort, maximum, steps, max(0, snap.per_day), _per_day_after(snap, maximum), snap.days_left,
                      snap.period.next_payday, short)
