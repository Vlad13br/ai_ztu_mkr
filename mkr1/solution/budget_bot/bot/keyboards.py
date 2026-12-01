
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from budget_bot.db.models import Account
from budget_bot.domain.categories import CATEGORY_NAMES, EMOJI, INSTALLMENT, is_generic_merchant
from budget_bot.domain.groups import GROUPABLE, NEED, group_of


def tx_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✏️ Змінити категорію", callback_data=f"cat:{tx_id}")
    ]])


def suggestion_keyboard(tx_id: str, category: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ Так: {category}",
                             callback_data=f"setcat:{tx_id}:{CATEGORY_NAMES.index(category)}"),
        InlineKeyboardButton(text="✏️ Інша", callback_data=f"cat:{tx_id}"),
    ]])


def categories_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text=f"{EMOJI.get(name, '')} {name}", callback_data=f"setcat:{tx_id}:{i}")
               for i, name in enumerate(CATEGORY_NAMES)]
    return InlineKeyboardMarkup(inline_keyboard=[buttons[i:i + 2] for i in range(0, len(buttons), 2)])


def accounts_keyboard(accounts: list[Account]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"{'✅' if a.tracked else '⬜'} {a.title}", callback_data=f"acc:{a.id}")]
            for a in accounts if a.kind == "card" and a.currency_code == 980]
    rows.append([InlineKeyboardButton(text="Готово ▶️", callback_data="acc_done")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recurring_keyboard(payments) -> InlineKeyboardMarkup:
    rows = []
    for p in payments:
        label = p.description[:20]
        unneeded = InlineKeyboardButton(text="🚫", callback_data=f"rec:{p.id}:u")
        if p.confirmed is False:
            continue
        if getattr(p, "unneeded", False):
            rows.append([InlineKeyboardButton(text=f"↩️ потрібна: {label}", callback_data=f"rec:{p.id}:u")])
        elif p.confirmed is None:
            rows.append([InlineKeyboardButton(text=f"✅ {label}", callback_data=f"rec:{p.id}:1"),
                         InlineKeyboardButton(text="❌ не регулярний", callback_data=f"rec:{p.id}:0"), unneeded])
        else:
            row = [InlineKeyboardButton(text=f"🗑 Більше не плачу: {label}", callback_data=f"rec:{p.id}:0"), unneeded]
            if p.category == INSTALLMENT and getattr(p, "total_payments", None) is None:
                row.append(InlineKeyboardButton(text="⏳ Термін", callback_data=f"instq:{p.id}"))
            rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


INFO_BUTTON = "ℹ️ Info"


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=INFO_BUTTON)]],
                               resize_keyboard=True, is_persistent=True)


def intent_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Заплановано", callback_data=f"intent:{tx_id}:p"),
        InlineKeyboardButton(text="⚡ Імпульс", callback_data=f"intent:{tx_id}:i"),
        InlineKeyboardButton(text="🎯 Потрібно було", callback_data=f"intent:{tx_id}:n"),
    ]])


def after_choice_keyboard(tx_id: str, idx: int, description: str, allow_remember: bool = True) -> InlineKeyboardMarkup:
    rows = []
    if allow_remember and not is_generic_merchant(description):
        rows.append([InlineKeyboardButton(text=f"🔁 Запамʼятати для «{description[:20]}»",
                                          callback_data=f"catall:{tx_id}:{idx}")])
    rows.append([InlineKeyboardButton(text="Лише цього разу", callback_data=f"once:{tx_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def income_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💵 Дохід (підробіток, подарунок)", callback_data=f"inc:{tx_id}:d")],
        [InlineKeyboardButton(text="👤 Повернули борг / скинулись", callback_data=f"inc:{tx_id}:b")],
        [InlineKeyboardButton(text="↩️ Повернення за покупку", callback_data=f"inc:{tx_id}:r")],
        [InlineKeyboardButton(text="🔄 Мої гроші з іншої картки", callback_data=f"inc:{tx_id}:o")],
    ])


def charts_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📉 Темп місяця", callback_data="chart:pace"),
         InlineKeyboardButton(text="🎯 Ліміти", callback_data="chart:limits")],
        [InlineKeyboardButton(text="📊 Категорії", callback_data="chart:cats"),
         InlineKeyboardButton(text="📈 По місяцях", callback_data="chart:months")],
    ])


def own_transfer_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🔄 Не витрата (просто перекинув)", callback_data=f"own:{tx_id}")]]
    return InlineKeyboardMarkup(inline_keyboard=rows + categories_keyboard(tx_id).inline_keyboard)


def worth_keyboard(tx_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👍 Так", callback_data=f"worth:{tx_id}:y"),
        InlineKeyboardButton(text="👎 Ні", callback_data=f"worth:{tx_id}:n"),
    ]])


def groups_keyboard(overrides: dict[str, str]) -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text=f"{'🧱' if group_of(c, overrides) == NEED else '💚'} {c}",
                                    callback_data=f"grp:{i}") for i, c in enumerate(GROUPABLE)]
    return InlineKeyboardMarkup(inline_keyboard=[buttons[i:i + 2] for i in range(0, len(buttons), 2)])


def opportunity_keyboard(track_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💪 Спробую", callback_data=f"op:try:{track_id}"),
        InlineKeyboardButton(text="🙅 Не зараз", callback_data=f"op:no:{track_id}"),
    ]])


INSTALLMENT_TOTALS = (2, 3, 4, 6, 10, 12)
INSTALLMENT_LEFT = (1, 2, 3, 4, 6, 10, 12)


def installment_keyboard(ref: str) -> InlineKeyboardMarkup:
    """ref: «t<tx_id>» — скільки всього (цей перший), «p<id>» — скільки ще лишилось."""
    counts = INSTALLMENT_TOTALS if ref.startswith("t") else INSTALLMENT_LEFT
    buttons = [InlineKeyboardButton(text=str(n), callback_data=f"inst:{ref}:{n}") for n in counts]
    return InlineKeyboardMarkup(inline_keyboard=[
        buttons[:4], buttons[4:],
        [InlineKeyboardButton(text="✍️ Інше", callback_data=f"inst:{ref}:x"),
         InlineKeyboardButton(text="♾ Без терміну", callback_data=f"inst:{ref}:0")],
    ])
