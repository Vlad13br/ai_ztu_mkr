from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from budget_bot.db import repo
from budget_bot.db.models import Account, Transaction
from budget_bot.domain.categories import OTHER, OWN_TRANSFER, TRANSFERS, TxText, categorize, is_excluded, matched_rule

_UPDATABLE = ("amount", "operation_amount", "balance", "hold", "cashback", "commission")


def item_to_fields(account_id: str, item: dict) -> dict:
    mcc = int(item.get("mcc", 0))
    return {
        "id": item["id"],
        "account_id": account_id,
        "time": int(item["time"]),
        "amount": int(item["amount"]),
        "operation_amount": int(item.get("operationAmount", item["amount"])),
        "currency_code": int(item.get("currencyCode", 980)),
        "balance": int(item.get("balance", 0)),
        "mcc": mcc,
        "original_mcc": int(item.get("originalMcc", mcc)),
        "hold": bool(item.get("hold", False)),
        "cashback": int(item.get("cashbackAmount", 0)),
        "commission": int(item.get("commissionRate", 0)),
        "description": item.get("description", ""),
        "counter_name": item.get("counterName"),
        "comment": item.get("comment"),
    }


async def _update_existing(session: AsyncSession, existing: Transaction, fields: dict) -> Transaction:
    if not existing.hold and fields["hold"]:
        return existing   # запізніла подія «в обробці» не затирає вже остаточну транзакцію
    for name in _UPDATABLE:
        setattr(existing, name, fields[name])
    await session.flush()
    return existing


async def ingest_item(session: AsyncSession, account: Account, item: dict) -> tuple[Transaction, bool]:
    fields = item_to_fields(account.id, item)
    existing = await session.get(Transaction, fields["id"])
    if existing is not None:
        return await _update_existing(session, existing, fields), False

    rules = await repo.user_rules(session, account.user_id)
    jars = await repo.jar_titles(session, account.user_id)
    text = TxText(amount=fields["amount"], mcc=fields["mcc"], original_mcc=fields["original_mcc"],
                  description=fields["description"], counter_name=fields["counter_name"],
                  comment=fields["comment"])
    category = categorize(text, rules, jars)
    mark = "rule" if matched_rule(text, rules) else None  # користувач уже пояснив — не перепитуємо
    if (account.type == "fop" and fields["amount"] < 0 and mark is None
            and category in (TRANSFERS, OTHER)):
        category = OWN_TRANSFER   # з ФОП гроші йдуть лише на картку — це не витрата і не питання
    # вебхук і backfill можуть вставляти той самий id паралельно — конфлікт = оновлення
    result = await session.execute(
        insert(Transaction)
        .values(**fields, category=category, excluded=is_excluded(category), mark=mark)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    tx = await session.get(Transaction, fields["id"], populate_existing=True)
    if result.rowcount == 0:
        return await _update_existing(session, tx, fields), False
    await repo.adopt_recurring_alias(session, account.user_id, tx)
    return tx, True
