from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from budget_bot.domain.analysis import build_month_analysis, previous_period
from budget_bot.domain.analytics import TxRow

KYIV = ZoneInfo("Europe/Kyiv")


def r(day, amount, desc="Ашан", category="Продукти", month=9, hour=12, intent=None, mcc=5411):
    return TxRow(time=int(datetime(2026, month, day, hour, tzinfo=KYIV).timestamp()), amount=amount,
                 category=category, description=desc, cashback=0, intent=intent, mcc=mcc)


def test_previous_period_between_last_two_salaries():
    salaries = [date(2026, 8, 7), date(2026, 9, 3), date(2026, 10, 6)]
    assert previous_period(date(2026, 10, 11), salaries, 5) == (date(2026, 9, 3), date(2026, 10, 6))
    start, end = previous_period(date(2026, 10, 11), [], 5)
    assert end == date(2026, 10, 5) and (end - start).days == 30


def test_month_analysis_facts():
    rows = [r(5, -500_000), r(6, -300_000, "Кафе", "Кафе й ресторани", intent="impulse"),
            r(7, -190_200, "ГУ ДПС", "Податки"), r(8, -100_000, "На банку", "Відкладено"),
            r(9, -900_000, "Viktoriia S.", "Кафе й ресторани", mcc=4829), r(20, -2_000_000, "Ноутбук", "Покупки")]
    history = [r(1, -1_200_000, month=6), r(1, -300_000, "Кафе", "Кафе й ресторани", month=7)]
    f = build_month_analysis(rows, history, {"Продукти": 950_000, "Кафе й ресторани": 200_000}, 3.0,
                             (date(2026, 9, 3), date(2026, 10, 6)), income_uah=4_800_000, savings_target=447_000,
                             goals=(3, 2), tz=KYIV, fixed=set(), answered=1)
    assert f["витрачено_грн"] == 37_000 and "податки_грн" not in f         # податки не враховуються взагалі
    assert f["зарплата_грн"] == 48_000 and f["залишилось_із_зарплати_грн"] == 10_000   # мінус відкладене, як в /overview
    assert f["відкладено_грн"] == 1_000 and f["план_відкладання_виконано"] is False
    limits = {l["категорія"]: l for l in f["ліміти"]}
    assert limits["Продукти"]["дотримано"] is True and limits["Кафе й ресторани"]["дотримано"] is False
    assert f["найбільші_покупки"][0] == {"магазин": "Ноутбук", "грн": 20_000, "дата": "20.09"}
    assert f["тижневі_цілі"] == {"поставлено": 3, "виконано": 2}
    assert f["імпульсних_покупок"] == 1
    cats = {c["категорія"]: c for c in f["категорії_проти_середнього"]}
    assert cats["Продукти"]["середнє_грн"] == 4_000
    assert "Viktoriia" not in str(f)


def test_format_analysis_header():
    from budget_bot.bot.texts import format_analysis
    f = {"період": "03.09–05.10", "витрачено_грн": 37_000, "податки_грн": 1_902, "зарплата_грн": 48_000,
         "залишилось_із_зарплати_грн": 11_000, "відкладено_грн": 1_000, "план_відкладання_грн": 4_470,
         "план_відкладання_виконано": False,
         "ліміти": [{"категорія": "Кафе й ресторани", "ліміт_грн": 2_000, "витрачено_грн": 12_000,
                     "дотримано": False, "різниця_грн": 10_000}],
         "тижневі_цілі": {"поставлено": 3, "виконано": 2}}
    text = format_analysis(f)
    assert "03.09–05.10" in text and "37 000 грн" in text and "1 000 грн з 4 470 грн" in text
    assert "1 з 1" not in text and "0 з 1" in text and "2 з 3" in text


async def test_analysis_uses_strong_model_and_purpose(session_factory, monkeypatch):
    from budget_bot.ai.client import AIResult
    from budget_bot.bot import control
    from budget_bot.db import repo
    from budget_bot.db.models import Transaction
    from tests.factories import client_info
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.payday = 5
        await repo.upsert_accounts(s, 1, client_info())
        s.add(Transaction(id="a1", account_id="acc_black", time=int(datetime(2026, 9, 20, 12, tzinfo=KYIV).timestamp()),
                          amount=-50_000, operation_amount=-50_000, currency_code=980, balance=0, mcc=5411,
                          original_mcc=5411, hold=False, cashback=0, commission=0, description="Ашан",
                          category="Продукти", excluded=False))
        await s.commit()
    calls = []

    class AI:
        enabled = True

        def __init__(self, name):
            self.name = name

        async def complete(self, system, user, max_tokens=350):
            calls.append((self.name, user, max_tokens))
            return AIResult("Підсумок: ок", 10, 10, 0, "gpt-5")

    class Rates:
        async def get(self):
            return 40.0
    monkeypatch.setattr(control, "_now", lambda c: datetime(2026, 10, 11, 12, tzinfo=KYIV))
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, ai=AI("fast"), ai_strong=AI("strong"),
                          rates=Rates())
    text = await control.analysis_text(ctx, 1)
    name, prompt, max_tokens = calls[0]
    assert name == "strong" and max_tokens >= 800 and "місячний розбір" in prompt.lower()
    assert "Підсумок: ок" in text and "500 грн" in text


async def test_monthly_analysis_sent_once_day_after_salary(session_factory, monkeypatch):
    from budget_bot import scheduler
    from budget_bot.db import repo
    async with session_factory() as s:
        u = await repo.get_or_create_user(s, 1)
        u.payday = 10
        await s.commit()
    sent = []

    async def analysis(ctx, uid):
        return "📆 аналіз"
    monkeypatch.setattr(scheduler, "analysis_text", analysis)

    async def send(chat_id, text, **kw):
        sent.append(text)
    ctx = SimpleNamespace(tz=KYIV, session_factory=session_factory, bot=SimpleNamespace(send_message=send))
    day_after = datetime(2026, 10, 11, 9, tzinfo=KYIV)
    await scheduler.maybe_monthly_analysis(ctx, u, day_after)
    await scheduler.maybe_monthly_analysis(ctx, u, day_after)
    await scheduler.maybe_monthly_analysis(ctx, u, datetime(2026, 10, 15, 9, tzinfo=KYIV))
    assert sent == ["📆 аналіз"]


def test_analysis_habits_skip_fixed_and_taxes_and_unanswered_impulses():
    rows = [r(1, -772_000, "Андрій", "Розстрочка"), r(1, -190_200, "ГУ ДПС", "Податки"),
            r(5, -50_000), r(6, -30_000)]   # 01.09 — вівторок
    f = build_month_analysis(rows, [], {}, 0, (date(2026, 9, 1), date(2026, 10, 1)), None, 0, (0, 0), KYIV,
                             fixed={"Андрій"})
    assert f["найдорожчий_день"]["день"] != "вт"
    assert all(m["магазин"] not in ("Андрій", "ГУ ДПС") for m in f["топ_магазинів"])
    assert "імпульсних_покупок" not in f


def test_format_analysis_says_current_limits():
    from budget_bot.bot.texts import format_analysis
    f = {"період": "03.09–05.10", "витрачено_грн": 1, "ліміти": [{"категорія": "Кафе", "ліміт_грн": 1,
         "витрачено_грн": 0, "дотримано": True, "різниця_грн": -1}]}
    assert "за нинішніми лімітами" in format_analysis(f)
