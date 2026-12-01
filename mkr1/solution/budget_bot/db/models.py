from datetime import date

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Telegram ID
    mono_token_enc: Mapped[str | None]
    mono_client_id: Mapped[str | None]
    webhook_secret: Mapped[str] = mapped_column(String, unique=True)
    payday: Mapped[int] = mapped_column(default=1)
    quiet_from: Mapped[int] = mapped_column(default=23)
    quiet_to: Mapped[int] = mapped_column(default=8)
    salary_pattern: Mapped[str | None]                      # напр. "acme" — опис надходження зарплати
    savings_monthly: Mapped[int] = mapped_column(BigInteger, default=0)  # план відкладання, коп./міс.
    savings_usd: Mapped[int] = mapped_column(BigInteger, default=10_000)  # план у $ (центи); має пріоритет
    protect_savings: Mapped[bool] = mapped_column(default=False)  # колишнє /goals 🔒 — більше не використовується


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str]  # "card" | "jar"
    type: Mapped[str | None]
    title: Mapped[str]
    currency_code: Mapped[int]
    balance: Mapped[int] = mapped_column(BigInteger)
    credit_limit: Mapped[int] = mapped_column(BigInteger, default=0)
    goal: Mapped[int | None] = mapped_column(BigInteger)
    tracked: Mapped[bool] = mapped_column(default=False)
    balance_at: Mapped[int | None]  # час, станом на який відомий balance (щоб старі події не затирали нові)
    last_synced_at: Mapped[int | None]


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    time: Mapped[int] = mapped_column(index=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    operation_amount: Mapped[int] = mapped_column(BigInteger)
    currency_code: Mapped[int]
    balance: Mapped[int] = mapped_column(BigInteger)
    mcc: Mapped[int]
    original_mcc: Mapped[int]
    hold: Mapped[bool]
    cashback: Mapped[int] = mapped_column(BigInteger)
    commission: Mapped[int] = mapped_column(BigInteger)
    description: Mapped[str]
    counter_name: Mapped[str | None]
    comment: Mapped[str | None]
    category: Mapped[str]
    excluded: Mapped[bool]
    mark: Mapped[str | None]
    intent: Mapped[str | None]  # planned / impulse / needed — відповідь на «Це було заплановано?»
    worth: Mapped[str | None]   # yes / no — «Покупка була варта своїх грошей?» (через кілька днів)


class CategoryRule(Base):
    __tablename__ = "category_rules"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    field: Mapped[str]
    pattern: Mapped[str]
    category: Mapped[str]


class Limit(Base):
    __tablename__ = "limits"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    category: Mapped[str] = mapped_column(String, primary_key=True)
    amount: Mapped[int] = mapped_column(BigInteger)


class PeriodLimitSet(Base):
    """Автоліміти, порахувані на початку періоду: до наступної зарплати не змінюються."""
    __tablename__ = "period_limit_sets"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    period_start: Mapped[str] = mapped_column(String, primary_key=True)  # ISO-дата початку періоду
    limits: Mapped[str]                                                  # JSON {категорія: коп.}


class RecurringPayment(Base):
    __tablename__ = "recurring_payments"
    __table_args__ = (UniqueConstraint("user_id", "description"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    description: Mapped[str]
    category: Mapped[str]
    amount: Mapped[int] = mapped_column(BigInteger)   # додатне, коп.
    day: Mapped[int]
    confirmed: Mapped[bool | None]                    # None — ще не вирішено, False — «не регулярний»
    aliases: Mapped[str | None]                       # інші назви того самого платежу, по одній на рядок
    unneeded: Mapped[bool] = mapped_column(default=False)  # 🚫 «непотрібна» — кандидат на скасування
    first_due: Mapped[str | None]                     # розстрочка: дата першого платежу (ISO)
    total_payments: Mapped[int | None]                # розстрочка: скільки всього платежів; 0 — без терміну

    def names(self) -> list[str]:
        return [self.description, *filter(None, (self.aliases or "").split("\n"))]


class NotificationLog(Base):
    __tablename__ = "notifications_log"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String, primary_key=True)
    sent_at: Mapped[int]


class PeriodIncome(Base):
    """Зарплата, яку користувач ввів сам (/income) — «чиста», без передоплати податків."""
    __tablename__ = "period_incomes"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    period_start: Mapped[str] = mapped_column(String, primary_key=True)  # ISO-дата початку періоду
    amount_usd: Mapped[int] = mapped_column(BigInteger)   # центи
    amount_uah: Mapped[int] = mapped_column(BigInteger)   # коп., за курсом на момент введення


class PlannedPurchase(Base):
    """Запланована покупка: поки відкрита — сума зарезервована; привʼязана покупка не бʼє по денному бюджету."""
    __tablename__ = "planned_purchases"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str]
    amount: Mapped[int] = mapped_column(BigInteger)   # коп., > 0
    due: Mapped[date | None]                          # лише для нагадування
    created_at: Mapped[int]
    closed_at: Mapped[int | None]
    tx_id: Mapped[str | None] = mapped_column(index=True)


class CategoryGroup(Base):
    """Зміна типової групи категорії (/groups): need — необхідне, value — важливе."""
    __tablename__ = "category_groups"
    __table_args__ = (UniqueConstraint("user_id", "category"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    category: Mapped[str]
    grp: Mapped[str]


class SavingsGoal(Base):
    """Довга накопичувальна ціль (/goals); прогрес — баланс банки (jar_id None — усі банки)."""
    __tablename__ = "savings_goals"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str]
    target: Mapped[int] = mapped_column(BigInteger)
    jar_id: Mapped[str | None]
    due: Mapped[date | None]
    created_at: Mapped[int]


class OpportunityTrack(Base):
    """Можливість: found — показали; trying — «спробую»; verified — перевірено через 30 днів; dismissed — «не зараз»."""
    __tablename__ = "opportunity_tracks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    key: Mapped[str]
    kind: Mapped[str]
    text: Mapped[str]
    effort: Mapped[int]
    target_kind: Mapped[str]
    target_name: Mapped[str]
    target_category: Mapped[str | None]
    ref: Mapped[int | None]
    expected: Mapped[int] = mapped_column(BigInteger)
    baseline: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str]
    created_at: Mapped[int]
    started_at: Mapped[int | None]
    result: Mapped[int | None] = mapped_column(BigInteger)
    checked_at: Mapped[int | None]

    @property
    def label(self) -> str:
        return self.target_name or "відкладати більше"


class AiLog(Base):
    """Журнал AI-запитів: що відправили, що отримали, скільки коштувало."""
    __tablename__ = "ai_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[int] = mapped_column(index=True)
    purpose: Mapped[str]
    request: Mapped[str]
    response: Mapped[str | None]
    tokens_in: Mapped[int] = mapped_column(default=0)
    tokens_out: Mapped[int] = mapped_column(default=0)
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    key_index: Mapped[int | None]
    ok: Mapped[bool]


class CoachGoal(Base):
    """Ціль, яку коуч поставив у тижневому розборі; через тиждень перевіряється."""
    __tablename__ = "coach_goals"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[int]
    kind: Mapped[str]
    name: Mapped[str]
    target: Mapped[int] = mapped_column(BigInteger)
    baseline: Mapped[int] = mapped_column(BigInteger)
    actual: Mapped[int | None] = mapped_column(BigInteger)
    done: Mapped[bool | None]
