from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction
from budget_bot.domain.categories import OWN_TRANSFER, Rule
from tests.factories import client_info


async def test_get_or_create_user_idempotent(session_factory):
    async with session_factory() as s:
        u1 = await repo.get_or_create_user(s, 42)
        await s.commit()
        u2 = await repo.get_or_create_user(s, 42)
        assert u1.id == u2.id == 42
        assert len(u1.webhook_secret) >= 32


async def test_upsert_accounts_defaults(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        accounts = await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        by_id = {a.id: a for a in accounts}
        assert by_id["acc_black"].tracked is True          # гривнева картка
        assert by_id["acc_usd"].tracked is False           # валютна
        assert by_id["jar1"].kind == "jar" and by_id["jar1"].tracked is False
        assert by_id["jar1"].goal == 3_000_000
        assert by_id["acc_black"].title == "black *1234"
        assert await repo.jar_titles(s, 1) == ["Відпустка"]
        assert {a.id for a in await repo.all_accounts(s, 1)} == {"acc_black", "acc_usd", "jar1"}


async def test_upsert_accounts_keeps_tracked_choice(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        await repo.toggle_tracked(s, "acc_black", 1)
        await s.commit()
        await repo.upsert_accounts(s, 1, client_info())
        await s.commit()
        assert (await s.get(Account, "acc_black")).tracked is False
        assert await repo.tracked_accounts(s, 1) == []


async def test_rules_roundtrip(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.add_rule(s, 1, "description", "Glovo", "Доставка їжі")
        await s.commit()
        assert await repo.user_rules(s, 1) == [Rule("description", "glovo", "Доставка їжі")]


async def test_apply_rule_to_past_marks_excluded(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        for i, desc in enumerate(["На чорну картку 7777", "Сільпо"]):
            s.add(Transaction(id=f"t{i}", account_id="acc_black", time=1, amount=-100,
                              operation_amount=-100, currency_code=980, balance=0, mcc=4829,
                              original_mcc=4829, hold=False, cashback=0, commission=0,
                              description=desc, category="Перекази людям", excluded=False))
        await s.commit()
        n = await repo.apply_rule_to_past(s, 1, "description", "на чорну картку 7777", OWN_TRANSFER)
        await s.commit()
        assert n == 1
        t0 = await s.get(Transaction, "t0")
        assert t0.category == OWN_TRANSFER and t0.excluded is True
        assert (await s.get(Transaction, "t1")).excluded is False


async def test_set_tx_category(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add(Transaction(id="t", account_id="acc_black", time=1, amount=-100,
                          operation_amount=-100, currency_code=980, balance=0, mcc=5411,
                          original_mcc=5411, hold=False, cashback=0, commission=0,
                          description="X", category="Продукти", excluded=False))
        await s.commit()
        tx = await repo.set_tx_category(s, "t", OWN_TRANSFER)
        assert tx.category == OWN_TRANSFER and tx.excluded is True
        assert await repo.set_tx_category(s, "missing", OWN_TRANSFER) is None


async def test_user_by_secret_and_connected(session_factory):
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 7)
        await repo.save_mono_connection(s, u, "enc", "client1")
        await s.commit()
        assert (await repo.user_by_secret(s, u.webhook_secret)).id == 7
        assert await repo.user_by_secret(s, "nope") is None
        assert [x.id for x in await repo.connected_users(s)] == [7]


async def test_tx_rows_filters_by_time(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        for i, t in enumerate([99, 100, 199, 200]):
            s.add(Transaction(id=f"r{i}", account_id="acc_black", time=t, amount=-1,
                              operation_amount=-1, currency_code=980, balance=0, mcc=5411,
                              original_mcc=5411, hold=False, cashback=0, commission=0,
                              description="A", category="Продукти", excluded=False))
        await s.commit()
        rows = await repo.tx_rows(s, 1, 100, 200)
        assert sorted(r.time for r in rows) == [100, 199]


async def test_empty_rule_pattern_rejected(session_factory):
    import pytest
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        with pytest.raises(ValueError):
            await repo.add_rule(s, 1, "description", "  ", "Інше")
        with pytest.raises(ValueError):
            await repo.apply_rule_to_past(s, 1, "description", "", "Інше")


async def test_tx_rows_only_tracked_uah_cards(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        (await s.get(Account, "acc_usd")).tracked = True
        for i, acc in enumerate(["acc_black", "acc_usd"]):
            s.add(Transaction(id=f"c{i}", account_id=acc, time=150, amount=-1,
                              operation_amount=-1, currency_code=980, balance=0, mcc=5411,
                              original_mcc=5411, hold=False, cashback=0, commission=0,
                              description="A", category="Продукти", excluded=False))
        await s.commit()
        assert [r.amount for r in await repo.tx_rows(s, 1, 100, 200)] == [-1]
        await repo.toggle_tracked(s, "acc_black", 1)
        await s.commit()
        assert await repo.tx_rows(s, 1, 100, 200) == []


def _tx(id_, desc, mcc=5411, category="Інше", mark=None):
    return Transaction(id=id_, account_id="acc_black", time=1, amount=-100, operation_amount=-100,
                       currency_code=980, balance=0, mcc=mcc, original_mcc=mcc, hold=False,
                       cashback=0, commission=0, description=desc, category=category,
                       excluded=False, mark=mark)


async def test_set_tx_category_marks_manual(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add(_tx("t", "X"))
        await s.commit()
        tx = await repo.set_tx_category(s, "t", OWN_TRANSFER)
        assert tx.mark == "manual"


async def test_recategorize_all_respects_rules_and_manual(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add_all([_tx("a", "Ашан", category="Інше"),
                   _tx("b", "Ivan P.", mcc=4829, category="Перекази людям"),
                   _tx("c", "Ашан", category="Кафе й ресторани", mark="manual")])
        await repo.add_rule(s, 1, "description", "ivan p.", OWN_TRANSFER)
        await s.commit()
        changed = await repo.recategorize_all(s, 1)
        await s.commit()
        assert changed == 2
        assert (await s.get(Transaction, "a")).category == "Продукти"
        b = await s.get(Transaction, "b")
        assert b.category == OWN_TRANSFER and b.excluded is True
        assert (await s.get(Transaction, "c")).category == "Кафе й ресторани"


async def test_limits_set_update_delete(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.set_limit(s, 1, "Кафе й ресторани", 300_000)
        await repo.set_limit(s, 1, "Кафе й ресторани", 400_000)
        await repo.set_limit(s, 1, "Розваги", 100_000)
        await repo.set_limit(s, 1, "Розваги", 0)                 # 0 — вимкнено
        await repo.set_limit(s, 1, "Продукти", 500_000)
        await repo.set_limit(s, 1, "Продукти", None)             # None — назад до автоматичного
        await s.commit()
        assert await repo.limits_for(s, 1) == {"Кафе й ресторани": 400_000, "Розваги": 0}


async def test_log_once(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        assert await repo.log_once(s, 1, "k", 10) is True
        await s.commit()
        assert await repo.log_once(s, 1, "k", 11) is False


async def test_sync_recurring_keeps_decisions(session_factory):
    from budget_bot.domain.recurring import RecurringCandidate
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.sync_recurring(s, 1, [RecurringCandidate("Андрій", "Розстрочка", 772_000, 17)])
        p = (await repo.recurring_list(s, 1))[0]
        assert p.confirmed is None
        assert (await repo.set_recurring(s, p.id, 1, True)).confirmed is True
        assert await repo.set_recurring(s, p.id, 2, False) is None   # чужий
        await repo.sync_recurring(s, 1, [RecurringCandidate("Андрій", "Розстрочка", 800_000, 18)])
        await s.commit()
        [p] = await repo.confirmed_recurring(s, 1)
        assert p.confirmed is True and p.amount == 800_000 and p.day == 18


async def test_salary_dates_match_pattern_case_insensitive(session_factory):
    from datetime import date
    from zoneinfo import ZoneInfo
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.salary_pattern = "acme"
        await repo.upsert_accounts(s, 1, client_info())
        s.add_all([_tx("s1", "Від: Acme LLC"), _tx("s2", "Сільпо")])
        (await s.get(Transaction, "s1")).amount = 116_700
        (await s.get(Transaction, "s1")).time = 1_786_440_000   # 2026-08-11
        (await s.get(Transaction, "s2")).amount = 5_000
        await s.commit()
        assert await repo.salary_dates(s, u, ZoneInfo("Europe/Kyiv")) == [date(2026, 8, 11)]
        u.salary_pattern = None
        assert await repo.salary_dates(s, u, ZoneInfo("Europe/Kyiv")) == []


async def test_salary_dates_ignore_small_incomes_with_same_pattern(session_factory):
    from zoneinfo import ZoneInfo
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.salary_pattern = "acme"
        await repo.upsert_accounts(s, 1, client_info())
        for i, (amount, ts) in enumerate([(116_700, 1_786_440_000), (110_600, 1_788_860_000),
                                          (5_000, 1_789_900_000)]):
            t = _tx(f"s{i}", "Від: Acme LLC")
            t.amount, t.time = amount, ts
            s.add(t)
        await s.commit()
        assert len(await repo.salary_dates(s, u, ZoneInfo("Europe/Kyiv"))) == 2


async def test_log_once_survives_concurrent_duplicate(session_factory):
    async with session_factory() as a, session_factory() as b:
        await repo.get_or_create_user(a, 1)
        await a.commit()
        assert await repo.log_once(a, 1, "k", 1) is True
        await a.commit()
        assert await repo.log_once(b, 1, "k", 2) is False   # без IntegrityError


async def test_period_income_set_and_replace(session_factory):
    from datetime import date
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.set_period_income(s, 1, date(2026, 10, 6), 105_000, 4_693_500)
        await repo.set_period_income(s, 1, date(2026, 10, 6), 110_000, 4_917_000)
        await s.commit()
        inc = await repo.period_income(s, 1, date(2026, 10, 6))
        assert (inc.amount_usd, inc.amount_uah) == (110_000, 4_917_000)
        assert await repo.period_income(s, 1, date(2026, 9, 3)) is None


async def test_set_intent_checks_owner(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add(_tx("i1", "Кафе"))
        await s.commit()
        assert await repo.set_intent(s, "i1", 2, "impulse") is None
        tx = await repo.set_intent(s, "i1", 1, "impulse")
        assert tx.intent == "impulse" and tx.mark is None
        assert await repo.set_intent(s, "nope", 1, "impulse") is None


async def test_count_logs_by_prefix(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        for key in ("ask:2026-10-11:a", "ask:2026-10-11:b", "ask:2026-10-12:c", "limit:x"):
            await repo.log_once(s, 1, key, 1)
        await s.commit()
        assert await repo.count_logs(s, 1, "ask:2026-10-11:") == 2


async def test_ai_log_roundtrip(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.add_ai_log(s, user_id=1, created_at=100, purpose="ask", request="{}", response="ok",
                              tokens_in=10, tokens_out=5, cost_micro_usd=4, key_index=0, ok=True)
        await repo.add_ai_log(s, user_id=1, created_at=200, purpose="tips", request="{}", response="429",
                              tokens_in=0, tokens_out=0, cost_micro_usd=0, key_index=None, ok=False)
        await s.commit()
        logs = await repo.recent_ai_logs(s, 1)
        assert [l.purpose for l in logs] == ["tips", "ask"]
        assert await repo.ai_usage_since(s, 1, 150) == (1, 0)
        assert await repo.ai_usage_since(s, 1, 0) == (2, 4)


async def test_tx_rows_carry_intent_and_id(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        t = _tx("r1", "Кафе")
        t.intent = "planned"
        s.add(t)
        await s.commit()
        [row] = await repo.tx_rows(s, 1, 0, 10)
        assert row.intent == "planned" and row.id == "r1"


async def test_fixed_descriptions_include_aliases(session_factory):
    from budget_bot.db.models import RecurringPayment
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        s.add_all([RecurringPayment(user_id=1, description="Андрій", category="Розстрочка", amount=772_000,
                                    day=17, confirmed=True, aliases="Andrii L."),
                   RecurringPayment(user_id=1, description="Сільпо", category="Продукти", amount=20_000,
                                    day=19, confirmed=None)])
        await s.commit()
        assert await repo.fixed_descriptions(s, 1) == {"Андрій", "Andrii L."}


async def _plans_seed(s):
    from tests.test_budget import tx, ts
    await repo.get_or_create_user(s, 1)
    await repo.get_or_create_user(s, 2)
    await repo.upsert_accounts(s, 1, client_info())
    s.add_all([tx("shoes", "acc_black", ts(2026, 10, 10), -300_000, "Intertop", "Одяг і взуття"),
               tx("cafe", "acc_black", ts(2026, 10, 11), -10_000, "Кава", "Кафе й ресторани"),
               tx("tax", "acc_black", ts(2026, 10, 11), -50_000, "ЄП", "Податки", True),
               tx("refund", "acc_black", ts(2026, 10, 11), 20_000, "Повернення", "Покупки")])
    await s.commit()


async def test_set_worth_only_own_and_rows_carry_it(session_factory):
    from tests.test_budget import ts
    async with session_factory() as s:
        await _plans_seed(s)
        assert await repo.set_worth(s, "shoes", 2, "no") is None
        assert await repo.set_worth(s, "missing", 1, "no") is None
        assert (await repo.set_worth(s, "shoes", 1, "no")).worth == "no"
        await s.commit()
        rows = {r.id: r for r in await repo.tx_rows(s, 1, ts(2026, 10, 1), ts(2026, 10, 12))}
        assert rows["shoes"].worth == "no" and rows["cafe"].worth is None


async def test_log_keys_and_last_log_at(session_factory):
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.log_once(s, 1, "worth:a", 100)
        await repo.log_once(s, 1, "worth:b", 300)
        await repo.log_once(s, 1, "anomaly:x", 50)
        await s.commit()
        assert await repo.log_keys(s, 1, "worth:") == {"worth:a", "worth:b"}
        assert await repo.last_log_at(s, 1, "worth:") == 300
        assert await repo.last_log_at(s, 1, "nothing:") is None


async def test_manual_category_adopts_recurring_alias(session_factory):
    """Оплата розстрочки прийшла як «Перекази людям» на номер картки; користувач вручну ставить «Розстрочка» —
    нова назва стає аліасом платежу, інакше платіж лишається «несплаченим» і рахується двічі."""
    from budget_bot.db.models import RecurringPayment
    from tests.test_budget import tx, ts
    async with session_factory() as s:
        await repo.get_or_create_user(s, 1)
        await repo.upsert_accounts(s, 1, client_info())
        s.add(RecurringPayment(user_id=1, description="Андрій", category="Розстрочка", amount=772_000,
                               day=17, confirmed=True))
        s.add(tx("card", "acc_black", ts(2026, 10, 16), -772_000, "552324******4560", "Перекази людям"))
        await s.commit()
        await repo.set_tx_category(s, "card", "Розстрочка", user_id=1)
        assert "552324******4560" in await repo.fixed_descriptions(s, 1)
