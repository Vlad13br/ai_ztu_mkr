from types import SimpleNamespace as NS

from budget_bot.domain.anomalies import Anomaly
from budget_bot.domain.habits import HabitForecast
from budget_bot.domain.opportunities import Opportunity, find_opportunities, new_payment_notes, rank
from budget_bot.domain.structure import Shift


def habit(overshoot):
    return HabitForecast(100_000, 90_000, 2_000_000, overshoot, (), True)


def pay(id_, desc, amount, confirmed=True, unneeded=False):
    return NS(id=id_, description=desc, amount=amount, confirmed=confirmed, unneeded=unneeded,
              category="Підписки", first_due=None, total_payments=None)


def goal(title, target, saved, per_month=None, due=None, id_=7):
    return NS(id=id_, title=title, target=target, saved=saved, per_month=per_month, due=due,
              pct=min(100, saved * 100 // target))


def test_raise_savings_only_with_real_surplus():
    [o] = find_opportunities(habit=habit(-450_000))
    assert (o.kind, o.amount, o.effort, o.target_kind) == ("raise_savings", 220_000, 2, "savings")
    assert "~4 500 грн" in o.text and "+2 200 грн/міс (/save)" in o.text
    assert find_opportunities(habit=habit(-150_000)) == []
    assert find_opportunities(habit=habit(300_000)) == []


def test_recurring_only_unneeded_and_new_payments_become_notes():
    payments = [pay(1, "Netflix", 24_000), pay(2, "Spotify", 20_000, unneeded=True), pay(3, "Gym", 90_000, False),
                pay(4, "iCloud", 4_000, None), pay(5, "Old", 50_000)]
    opps = find_opportunities(recurring=payments)
    assert [o.key for o in opps] == ["recurring:2"]
    assert opps[0].effort == 1 and opps[0].target_kind == "payment" and opps[0].ref == 2
    assert "Скасуй «Spotify»" in opps[0].text
    assert new_payment_notes(payments, {1, 3, 4}) == [
        "🆕 Новий регулярний платіж «Netflix» (~240 грн/міс) — познач у /recurring",
        "🆕 Новий регулярний платіж «iCloud» (~40 грн/міс) — познач у /recurring"]


def test_new_installment_is_not_an_opportunity():
    p = NS(id=7, description="Платіж RozetkaPay", category="Розстрочка", amount=263_300,
           confirmed=True, unneeded=False, first_due="2026-10-05", total_payments=6)
    assert find_opportunities(recurring=[p]) == []
    assert new_payment_notes([p], {7}) == [
        "🆕 Новий регулярний платіж «Платіж RozetkaPay» (~2 633 грн/міс) — познач у /recurring"]


def test_new_subscription_is_note_not_ranked_saving():
    p = NS(id=8, description="Netflix", category="Підписки", amount=30_000,
           confirmed=None, unneeded=False, first_due=None, total_payments=None)
    assert find_opportunities(recurring=[p]) == []


def test_unneeded_installment_is_never_cancel_advice():
    p = NS(id=9, description="Андрій", category="Розстрочка", amount=772_000,
           confirmed=True, unneeded=True, first_due=None, total_payments=0)
    assert find_opportunities(recurring=[p]) == []


def test_rank_by_benefit_over_effort():
    sub = Opportunity("recurring", "r", "", 25_000, 1)
    taxi = Opportunity("save", "t", "", 60_000, 3)
    cafe = Opportunity("save", "c", "", 120_000, 3)
    more = Opportunity("raise_savings", "m", "", 50_000, 2)
    assert [o.key for o in rank([sub, taxi, cafe, more])] == ["c", "m", "r", "t"]
