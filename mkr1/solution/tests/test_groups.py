from budget_bot.db import repo
from budget_bot.domain.analytics import TxRow
from budget_bot.domain.groups import NEED, VALUE, group_of, group_split


def r(amount, category, worth=None):
    return TxRow(1, amount, category, "x", 0, worth=worth)


def test_default_and_override_groups():
    assert group_of("Продукти", {}) == NEED and group_of("Спорт", {}) == VALUE
    assert group_of("Спорт", {"Спорт": NEED}) == NEED
    assert group_of("Кафе й ресторани", {"Кафе й ресторани": "щось"}) == VALUE   # сміття ігнорується


def test_group_split_with_excess():
    rows = [r(-100_000, "Продукти"), r(-50_000, "Спорт"), r(-30_000, "Покупки", worth="no"),
            r(-20_000, "Покупки", worth="yes"), r(5_000, "Спорт"), r(-999_000, "Податки"),
            r(-40_000, "Кафе й ресторани")]
    s = group_split(rows, {"Кафе й ресторани": NEED})
    assert (s.need, s.value, s.excess) == (140_000, 65_000, 30_000)


async def test_toggle_group_roundtrip(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        assert await repo.toggle_group(s, 1, "Спорт") == NEED
        assert await repo.group_overrides(s, 1) == {"Спорт": NEED}
        assert await repo.toggle_group(s, 1, "Спорт") == VALUE
        assert await repo.group_overrides(s, 1) == {}            # знову типова — рядок прибрано
        assert await repo.toggle_group(s, 1, "Продукти") == VALUE
        assert await repo.group_overrides(s, 1) == {"Продукти": VALUE}
