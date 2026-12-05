"""Обмен SP↔CP и автоконвертация излишков в конце периода.

Курс фиксированный: 1 SP = 3 CP. Обмен меняет только кошельки
(`sp_balance` / `cp_balance`), но не `sp_earned` / `cp_earned`, поэтому
нормы и активность остаются прежними. Это исключает арбитраж: нельзя
накрутить CP, обменять их в SP и снова закрыть норму.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Operation, OperationKind, User, utcnow
from bot.services.economy import (
    CP_PER_SP,
    balance_ratio,
    get_window_totals_map,
)
from bot.services.periods import Window
from bot.services.rules import Rules
from bot.services.state import get_setting, set_setting
from bot.services.users import is_frozen_now

AUTO_CONVERT_KEY = "autoconvert_last_period"


@dataclass(frozen=True, slots=True)
class ExchangeResult:
    give: str
    amount: int
    received: float
    sp_balance: float
    cp_balance: float


def parse_exchange_amount(raw: str) -> int:
    """Сумма обмена — только целое положительное число."""
    try:
        value = float(raw.replace(",", "."))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Нужно целое число, например 3 или 10") from exc
    if not math.isfinite(value):
        raise ValueError("Нужно обычное число, не nan и не бесконечность")
    if value <= 0 or not value.is_integer():
        raise ValueError("Обмен работает целыми шагами: 1, 3, 10")
    return int(value)


async def exchange(
    session: AsyncSession,
    *,
    user: User,
    give: str,
    amount: int,
    now: datetime | None = None,
) -> ExchangeResult:
    """Меняет валюту на кошельке. `give` — какую валюту отдаёт участник."""
    give = give.lower()
    if give not in {"sp", "cp"}:
        raise ValueError("Валюта обмена должна быть sp или cp")
    if amount <= 0:
        raise ValueError("Сумма должна быть положительной")

    now = now or utcnow()
    if give == "sp":
        if user.sp_balance + 1e-9 < amount:
            raise ValueError("Недостаточно SP на кошельке")
        received = round(amount * CP_PER_SP, 2)
        user.sp_balance = round(user.sp_balance - amount, 2)
        user.cp_balance = round(user.cp_balance + received, 2)
        sp_amount, cp_amount = -amount, received
        note = f"Обмен: {amount} SP → {received:g} CP"
    else:
        if amount % int(CP_PER_SP) != 0:
            raise ValueError("Для обмена CP → SP сумма должна быть кратна 3")
        if user.cp_balance + 1e-9 < amount:
            raise ValueError("Недостаточно CP на кошельке")
        received = round(amount / CP_PER_SP, 2)
        user.cp_balance = round(user.cp_balance - amount, 2)
        user.sp_balance = round(user.sp_balance + received, 2)
        cp_amount, sp_amount = -amount, received
        note = f"Обмен: {amount} CP → {received:g} SP"

    session.add(
        Operation(
            user_id=user.id,
            kind=OperationKind.EXCHANGE,
            sp_amount=sp_amount,
            cp_amount=cp_amount,
            comment=note,
            created_at=now,
        )
    )
    await session.flush()

    return ExchangeResult(
        give=give,
        amount=amount,
        received=received,
        sp_balance=user.sp_balance,
        cp_balance=user.cp_balance,
    )


async def run_auto_convert(
    session: AsyncSession,
    *,
    window: Window,
    rules: Rules,
    now: datetime | None = None,
) -> int:
    """Конвертирует излишек закрывших норму. Возвращает число операций.

    Работает один раз на завершённый период: ключ в `bot_settings`
    хранит дату конца периода. Меняется только кошелёк.
    """
    if not rules.auto_convert:
        return 0

    period_key = window.end_date.isoformat()
    if await get_setting(session, AUTO_CONVERT_KEY) == period_key:
        return 0

    now = now or utcnow()
    totals = await get_window_totals_map(session, window.start, window.end)
    users = (await session.scalars(select(User).order_by(User.id))).all()

    step = int(CP_PER_SP)
    conversions = 0
    for user in users:
        if is_frozen_now(user, now=now):
            continue
        if user.immunity_until is not None and user.immunity_until > now:
            continue

        cp, sp = totals.get(user.id, (0.0, 0.0))
        ratio = balance_ratio(cp, sp, rules.cp_norm, rules.sp_norm)
        if ratio + 1e-9 < rules.balance_threshold:
            continue

        cp_deficit = max(0.0, rules.cp_norm - cp)
        sp_deficit = max(0.0, rules.sp_norm - sp)
        cp_surplus = max(0.0, cp - rules.cp_norm)
        sp_surplus = max(0.0, sp - rules.sp_norm)

        if cp_surplus > 0 and sp_deficit > 0:
            limit = int(
                min(cp_surplus, sp_deficit * step, float(user.cp_balance))
            )
            amount_cp = limit - (limit % step)
            if amount_cp < step:
                continue
            received_sp = round(amount_cp / CP_PER_SP, 2)
            user.cp_balance = round(user.cp_balance - amount_cp, 2)
            user.sp_balance = round(user.sp_balance + received_sp, 2)
            session.add(
                Operation(
                    user_id=user.id,
                    kind=OperationKind.EXCHANGE,
                    cp_amount=-amount_cp,
                    sp_amount=received_sp,
                    comment=(
                        f"Автоконвертация за {window.label}: "
                        f"{amount_cp} CP → {received_sp:g} SP"
                    ),
                    created_at=now,
                )
            )
            conversions += 1
        elif sp_surplus > 0 and cp_deficit > 0:
            limit = int(
                min(sp_surplus, cp_deficit / CP_PER_SP, float(user.sp_balance))
            )
            amount_sp = limit
            if amount_sp < 1:
                continue
            received_cp = round(amount_sp * CP_PER_SP, 2)
            user.sp_balance = round(user.sp_balance - amount_sp, 2)
            user.cp_balance = round(user.cp_balance + received_cp, 2)
            session.add(
                Operation(
                    user_id=user.id,
                    kind=OperationKind.EXCHANGE,
                    sp_amount=-amount_sp,
                    cp_amount=received_cp,
                    comment=(
                        f"Автоконвертация за {window.label}: "
                        f"{amount_sp} SP → {received_cp:g} CP"
                    ),
                    created_at=now,
                )
            )
            conversions += 1

    await set_setting(session, AUTO_CONVERT_KEY, period_key)
    await session.flush()
    return conversions
