from budget_bot.domain.categories import (
    CAFES, CATEGORY_NAMES, DELIVERY, GROCERIES, INCOME, OTHER, OWN_TRANSFER,
    SAVINGS, TAXI, TRANSFERS, Rule, TxText, categorize, is_excluded,
)


def tx(amount=-10_000, mcc=0, original_mcc=None, description="", **kw):
    return TxText(amount=amount, mcc=mcc,
                  original_mcc=mcc if original_mcc is None else original_mcc,
                  description=description, **kw)


def test_grocery_by_mcc():
    assert categorize(tx(mcc=5411, description="Сільпо")) == GROCERIES


def test_delivery_hint_beats_mcc():
    assert categorize(tx(mcc=5814, description="Glovo")) == DELIVERY


def test_fast_food_without_hint_is_cafe():
    assert categorize(tx(mcc=5814, description="McDonald's")) == CAFES


def test_bolt_food_is_delivery_but_bolt_is_taxi():
    assert categorize(tx(mcc=4121, description="Bolt Food")) == DELIVERY
    assert categorize(tx(mcc=4121, description="Bolt")) == TAXI


def test_user_rule_has_priority():
    rules = [Rule(field="description", pattern="сільпо", category=CAFES)]
    assert categorize(tx(mcc=5411, description="Сільпо"), rules) == CAFES


def test_rule_on_counter_name():
    rules = [Rule(field="counter_name", pattern="олена", category=TRANSFERS)]
    assert categorize(tx(mcc=4829, description="Переказ", counter_name="Олена П."), rules) == TRANSFERS


def test_jar_topup_is_savings():
    t = tx(mcc=4829, description="На банку «Відпустка»")
    assert categorize(t, jar_titles=["Відпустка"]) == SAVINGS


def test_from_jar_is_own_transfer():
    t = tx(amount=50_000, mcc=4829, description="З банки «Відпустка»")
    assert categorize(t, jar_titles=["Відпустка"]) == OWN_TRANSFER


def test_own_card_transfer_excluded():
    assert categorize(tx(mcc=4829, description="На білу картку")) == OWN_TRANSFER


def test_salary_is_income():
    assert categorize(tx(amount=3_000_000, mcc=4829, description="Зарплата ТОВ Ромашка")) == INCOME


def test_refund_keeps_spending_category():
    assert categorize(tx(amount=1_000, mcc=5411, description="Сільпо")) == GROCERIES


def test_transfer_to_person():
    assert categorize(tx(mcc=4829, description="Іван І.")) == TRANSFERS


def test_unknown_mcc_is_other():
    assert categorize(tx(mcc=1234, description="???")) == OTHER


def test_original_mcc_fallback():
    assert categorize(tx(mcc=1234, original_mcc=5411, description="Shop")) == GROCERIES


def test_is_excluded():
    assert is_excluded(SAVINGS) and is_excluded(OWN_TRANSFER) and is_excluded(INCOME)
    assert not is_excluded(GROCERIES)


def test_category_names_stable_and_unique():
    assert len(CATEGORY_NAMES) == len(set(CATEGORY_NAMES))
    assert CATEGORY_NAMES[0] == GROCERIES


def test_personal_categories_by_mcc():
    from budget_bot.domain.categories import CARE, CLOTHES, HOME, SPORT
    assert categorize(tx(mcc=5651, description="Modivo")) == CLOTHES
    assert categorize(tx(mcc=5655, description="Megasport")) == CLOTHES
    assert categorize(tx(mcc=7997, description="APOLLO NEXT")) == SPORT
    assert categorize(tx(mcc=7230, description="Barber")) == CARE
    assert categorize(tx(mcc=5712, description="Меблі")) == HOME


def test_gymbeam_is_sport_despite_food_mcc():
    from budget_bot.domain.categories import SPORT
    assert categorize(tx(mcc=5499, description="GymBeam")) == SPORT


def test_new_categories_are_counted_before_excluded_ones():
    from budget_bot.domain.categories import CARE, CLOTHES, GIFTS, HOME, INSTALLMENT, SPORT
    for name in (SPORT, CARE, GIFTS, INSTALLMENT, CLOTHES, HOME):
        assert not is_excluded(name)
        assert CATEGORY_NAMES.index(name) < CATEGORY_NAMES.index(SAVINGS)


def test_fop_taxes_are_recognized_and_excluded():
    from budget_bot.domain.categories import CATEGORIES, TAXES
    assert categorize(tx(mcc=4829, description="ГУ ДПС у Житомирській області/71040000")) == TAXES
    assert categorize(tx(mcc=4829, description="ГУК у Жит.обл/ТГ смт Народичі/18050400")) == TAXES
    assert categorize(tx(mcc=9311, description="Податок")) == TAXES
    assert CATEGORIES[TAXES] == "excluded"   # податки ФОП платить бухгалтер


def test_own_account_transfers_between_fop_and_cards():
    for desc in ("З гривневого рахунку ФОП", "На гривневий рахунок ФОП", "З доларового рахунку ФОП",
                 "Переказ між власними рахунками"):
        assert categorize(tx(amount=100_000, mcc=4829, description=desc)) == OWN_TRANSFER
        assert categorize(tx(amount=-100_000, mcc=4829, description=desc)) == OWN_TRANSFER


def test_matched_rule_and_generic_merchants():
    from budget_bot.domain.categories import is_generic_merchant, matched_rule
    rules = [Rule(field="description", pattern="photocenter", category="Розваги")]
    assert matched_rule(tx(mcc=7221, description="PHOTOCENTER"), rules) == rules[0]
    assert matched_rule(tx(mcc=7221, description="Інше"), rules) is None
    assert is_generic_merchant("Нова пошта") and is_generic_merchant("LIQPAY*Shop")
    assert not is_generic_merchant("PHOTOCENTER")


def test_cancellation_never_becomes_income():
    assert categorize(tx(200_000, mcc=4829, description="Скасування. Олена К.")) == TRANSFERS
    assert categorize(tx(50_000, mcc=5968, description="Скасування. Shop")) == "Інше"
    assert categorize(tx(50_000, mcc=5812, description="Скасування. Кафе")) == "Кафе й ресторани"
