"""Ручные начисления и списания CP/SP.

Плюс идёт в зараШаркино и нормы, минус уменьшает только кошелёк. Дневные
потолки и счётчики раШарки не меняются. Минус пишется в журнал как
ADMIN_ADJUST с отрицательной суммой, чтобы /audit видел траты.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Operation, OperationKind, User, utcnow


@dataclass(frozen=True, slots=True)
class GrantResult:
    currency: str
    amount: float
    balance: float
    earned: float


def parse_amount(raw: str) -> float:
    """Принимает положительную сумму или отрицательную для списания."""
    try:
        amount = float(raw.replace(",", "."))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Нужно число, например 10, 2.5 или -3") from exc
    if not math.isfinite(amount):
        raise ValueError("Нужно обычное число, не nan и не бесконечность")
    amount = round(amount, 2)
    if amount == 0:
        raise ValueError("Сумма не должна быть нулевой")
    return amount


async def grant_points(
    session: AsyncSession,
    *,
    receiver: User,
    owner: User,
    currency: str,
    amount: float,
    comment: str = "",
    chat_id: int | None = None,
    message_id: int | None = None,
) -> GrantResult:
    """Начисляет или списывает CP/SP; минус трогает только кошелёк."""
    currency = currency.lower()
    if currency not in {"cp", "sp"}:
        raise ValueError("Валюта должна быть cp или sp")

    if not math.isfinite(amount):
        raise ValueError("Нужно обычное число, не nan и не бесконечность")
    amount = round(amount, 2)
    if amount == 0:
        raise ValueError("Сумма не должна быть нулевой")

    now = utcnow()
    action = "начисление" if amount > 0 else "списание"
    note = comment.strip() or f"Ручное {action}: {abs(amount):g} {currency.upper()}"

    if currency == "cp":
        kind = OperationKind.CP_MANUAL if amount > 0 else OperationKind.ADMIN_ADJUST
        old_balance, old_earned = receiver.cp_balance, receiver.cp_earned
        new_balance = max(0.0, round(old_balance + amount, 2))
        new_earned = (
            round(old_earned + amount, 2) if amount > 0 else old_earned
        )
        receiver.cp_balance, receiver.cp_earned = new_balance, new_earned
        applied = round(new_balance - old_balance, 2)
        cp_amount, sp_amount = applied, 0.0
        balance, earned = new_balance, new_earned
    else:
        kind = OperationKind.SP_MANUAL if amount > 0 else OperationKind.ADMIN_ADJUST
        old_balance, old_earned = receiver.sp_balance, receiver.sp_earned
        new_balance = max(0.0, round(old_balance + amount, 2))
        new_earned = (
            round(old_earned + amount, 2) if amount > 0 else old_earned
        )
        receiver.sp_balance, receiver.sp_earned = new_balance, new_earned
        applied = round(new_balance - old_balance, 2)
        cp_amount, sp_amount = 0.0, applied
        balance, earned = new_balance, new_earned

    session.add(
        Operation(
            user_id=receiver.id,
            source_user_id=owner.id,
            kind=kind,
            cp_amount=cp_amount,
            sp_amount=sp_amount,
            chat_id=chat_id,
            message_id=message_id,
            comment=note,
            created_at=now,
        )
    )
    await session.flush()

    return GrantResult(
        currency=currency,
        amount=applied,
        balance=balance,
        earned=earned,
    )
