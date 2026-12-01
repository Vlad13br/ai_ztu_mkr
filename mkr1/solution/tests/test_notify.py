import pytest

from budget_bot.bot.keyboards import accounts_keyboard, categories_keyboard, tx_keyboard
from budget_bot.bot.notify import is_quiet
from budget_bot.bot.parsing import parse_payday, parse_quiet
from budget_bot.bot.texts import format_tx_message
from budget_bot.db.models import Account, Transaction


def make_tx(**over):
    data = dict(id="ZuHWzqkKGVo=ZuHWzqkKGVo=", account_id="a", time=0, amount=-25_000,
                operation_amount=-25_000, currency_code=980, balance=1_000_000, mcc=5411,
                original_mcc=5411, hold=False, cashback=0, commission=0, description="Сільпо",
                counter_name=None, comment=None, category="Продукти", excluded=False, mark=None)
    data.update(over)
    return Transaction(**data)


@pytest.mark.parametrize("hour,expected", [(23, True), (2, True), (8, False), (12, False), (22, False)])
def test_is_quiet_wraps_midnight(hour, expected):
    assert is_quiet(hour, 23, 8) is expected


def test_is_quiet_same_day_range_and_disabled():
    assert is_quiet(14, 13, 15) is True
    assert is_quiet(15, 13, 15) is False
    assert is_quiet(3, 0, 0) is False


def test_format_tx_message():
    text = format_tx_message(make_tx())
    assert "-250 грн" in text and "Сільпо" in text and "🛒 Продукти" in text
    assert "Баланс: 10 000 грн" in text


def test_format_tx_message_hold_and_comment():
    text = format_tx_message(make_tx(hold=True, comment="за каву"))
    assert "⏳" in text and "за каву" in text


def test_format_tx_message_escapes_html():
    assert "&lt;script&gt;" in format_tx_message(make_tx(description="<script>"))


def test_callback_data_fits_telegram_limit():
    tx_id = "ZuHWzqkKGVo=ZuHWzqkKGVo="
    buttons = [b for row in categories_keyboard(tx_id).inline_keyboard for b in row]
    buttons += [b for row in tx_keyboard(tx_id).inline_keyboard for b in row]
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons)


def test_accounts_keyboard_marks_tracked():
    accs = [Account(id="a1", user_id=1, kind="card", title="black *1234", currency_code=980,
                    balance=0, credit_limit=0, tracked=True),
            Account(id="a2", user_id=1, kind="card", title="white *9999", currency_code=980,
                    balance=0, credit_limit=0, tracked=False)]
    rows = accounts_keyboard(accs).inline_keyboard
    assert rows[0][0].text.startswith("✅") and rows[1][0].text.startswith("⬜")
    assert rows[-1][0].callback_data == "acc_done"


def test_parse_payday():
    assert parse_payday("5") == 5
    for bad in [None, "", "0", "32", "x"]:
        with pytest.raises(ValueError):
            parse_payday(bad)


def test_parse_quiet():
    assert parse_quiet("23 8") == (23, 8)
    for bad in [None, "23", "24 8", "a b"]:
        with pytest.raises(ValueError):
            parse_quiet(bad)


def test_accounts_keyboard_hides_foreign_currency():
    accs = [Account(id="a1", user_id=1, kind="card", title="black *1234", currency_code=980,
                    balance=0, credit_limit=0, tracked=True),
            Account(id="a2", user_id=1, kind="card", title="white *9999", currency_code=840,
                    balance=0, credit_limit=0, tracked=False)]
    texts = [row[0].text for row in accounts_keyboard(accs).inline_keyboard]
    assert not any("9999" in t for t in texts)


def test_looks_like_token():
    from budget_bot.bot.parsing import looks_like_token
    assert looks_like_token("u3AulkpZFI1lIuGsik6vuPsVWqN7GoWs6o_MO2sdf301")
    for bad in ["привіт", "/report", "short", "u3AulkpZFI1lIuGsik6vuPsVWqN7GoWs6o MO2sdf301", "токен" * 10]:
        assert not looks_like_token(bad)


def test_transfer_to_person_asks_category_right_away():
    from budget_bot.bot.notify import notification
    text, kb = notification(make_tx(description="Viktoriia S.", mcc=4829, category="Перекази людям"))
    assert "На що" in text
    assert any(b.callback_data.startswith("setcat:") for row in kb.inline_keyboard for b in row)


def test_regular_purchase_has_change_button_only():
    from budget_bot.bot.notify import notification
    text, kb = notification(make_tx())
    assert "На що" not in text
    assert kb.inline_keyboard[0][0].callback_data.startswith("cat:")


def test_unknown_purchase_asks_category():
    from budget_bot.bot.notify import notification
    text, kb = notification(make_tx(description="PHOTOCENTER", mcc=7221, category="Інше"))
    assert "Не знаю, що це" in text
    assert kb.inline_keyboard[0][0].callback_data.startswith("setcat:")


def test_remembered_other_is_not_asked_again():
    from budget_bot.bot.notify import notification
    text, _ = notification(make_tx(description="PHOTOCENTER", mcc=7221, category="Інше", mark="rule"))
    assert "Не знаю" not in text


def test_after_choice_keyboard_offers_remember_or_once():
    from budget_bot.bot.keyboards import after_choice_keyboard
    data = [b.callback_data for row in after_choice_keyboard("t1", 3, "PHOTOCENTER").inline_keyboard for b in row]
    assert data == ["catall:t1:3", "once:t1"]
    generic = [b.callback_data for row in after_choice_keyboard("t1", 3, "Нова пошта").inline_keyboard for b in row]
    assert generic == ["once:t1"]


def test_income_keyboard_and_text():
    from budget_bot.bot.keyboards import income_keyboard
    from budget_bot.bot.texts import format_income_question
    data = [b.callback_data for row in income_keyboard("t1").inline_keyboard for b in row]
    assert data == ["inc:t1:d", "inc:t1:b", "inc:t1:r", "inc:t1:o"]
    text = format_income_question(make_tx(amount=60_000, description="Від: <Ілля>", category="Надходження"))
    assert "+600 грн" in text and "&lt;Ілля&gt;" in text and "Що це" in text
