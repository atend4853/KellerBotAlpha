"""Экономика: CP за сообщения и социальные бонусы.

Базовые правила заданы в `bot.services.rules`; владельцы меняют их через
команды без перезапуска. Ступени наград за текст фиксированы: 1–5 / 6–15 / 16–30.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import Operation, OperationKind, User, utcnow
from bot.services.activity import recompute_active_score
from bot.services.rules import Rules, get_rules
from bot.services.timeutils import local_day_bounds_utc

# (последний номер сообщения за сутки, награда в CP)
MESSAGE_TIERS: tuple[tuple[int, float], ...] = ((5, 1.0), (15, 0.5), (30, 0.2))

CP_EARN_KINDS = (
    OperationKind.CP_MESSAGE,
    OperationKind.CP_REACTION,
    OperationKind.CP_THANKS,
    OperationKind.CP_MANUAL,
)
SP_EARN_KINDS = (
    OperationKind.SP_AWARD,
    OperationKind.SP_MANUAL,
)
SOCIAL_KINDS = (
    OperationKind.CP_REACTION,
    OperationKind.CP_THANKS,
)

BONUS_REACTIONS = frozenset({"🧠", "🔥"})

REACTION_BONUS = 0.5
THANKS_BONUS = 0.5

# Курс обмена: 1 SP = 3 CP. Обмен меняет только кошельки, но не `earned`.
CP_PER_SP = 3.0


def norm_component(actual: float, norm: float) -> float:
    """Доля выполнения одной валюты: 0..1, не больше 100%."""
    if norm <= 0:
        return 1.0
    return min(max(actual, 0.0) / norm, 1.0)


def balance_ratio(
    cp: float,
    sp: float,
    cp_norm: float,
    sp_norm: float,
) -> float:
    """Балансовая норма: CP_ratio + SP_ratio.

    Порог 1.5 означает «минимум 50% по каждой валюте, сумма — 150%».
    Полностью заменить одно направление другим нельзя.
    """
    return norm_component(cp, cp_norm) + norm_component(sp, sp_norm)


def balance_cp_equivalent(cp: float, sp: float) -> float:
    """Справочный эквивалент для отображения: CP + 3 × SP."""
    return cp + CP_PER_SP * sp


def balance_met(
    cp: float,
    sp: float,
    cp_norm: float,
    sp_norm: float,
    threshold: float,
) -> bool:
    return balance_ratio(cp, sp, cp_norm, sp_norm) + 1e-9 >= threshold


def count_meaningful_chars(text: str) -> int:
    """Длина текста без лишних пробелов: 'привет   мир' -> 'привет мир'."""
    return len(" ".join(text.split()))


def message_reward_for(position: int) -> float:
    """Сколько CP даёт сообщение с указанным номером за сутки."""
    for last_position, reward in MESSAGE_TIERS:
        if position <= last_position:
            return reward
    return 0.0


@dataclass(frozen=True, slots=True)
class MessageReward:
    cp: float
    position: int
    cp_today: float
    daily_cap: float


async def _cp_sum(
    session: AsyncSession,
    user_id: int,
    kinds: tuple[OperationKind, ...],
    start: datetime,
    end: datetime,
    *,
    source_user_id: int | None = None,
) -> float:
    stmt = select(func.coalesce(func.sum(Operation.cp_amount), 0.0)).where(
        Operation.user_id == user_id,
        Operation.kind.in_(kinds),
        Operation.created_at >= start,
        Operation.created_at < end,
    )
    if source_user_id is not None:
        stmt = stmt.where(Operation.source_user_id == source_user_id)
    return float(await session.scalar(stmt) or 0.0)


async def _pair_count(
    session: AsyncSession,
    user_id: int,
    source_user_id: int,
    kind: OperationKind,
    start: datetime,
    end: datetime,
) -> int:
    stmt = select(func.count(Operation.id)).where(
        Operation.user_id == user_id,
        Operation.source_user_id == source_user_id,
        Operation.kind == kind,
        Operation.created_at >= start,
        Operation.created_at < end,
    )
    return int(await session.scalar(stmt) or 0)


async def _already_awarded(
    session: AsyncSession,
    kind: OperationKind,
    giver_id: int,
    chat_id: int | None,
    message_id: int | None,
) -> bool:
    if message_id is None:
        return False
    stmt = select(Operation.id).where(
        Operation.kind == kind,
        Operation.source_user_id == giver_id,
        Operation.chat_id == chat_id,
        Operation.message_id == message_id,
    )
    return await session.scalar(stmt) is not None


async def _today_cp_stats(
    session: AsyncSession,
    user: User,
    now: datetime,
) -> tuple[int, float]:
    day_start, day_end = local_day_bounds_utc(now, settings.timezone)
    stmt = select(
        func.count(Operation.id),
        func.coalesce(func.sum(Operation.cp_amount), 0.0),
    ).where(
        Operation.user_id == user.id,
        Operation.kind == OperationKind.CP_MESSAGE,
        Operation.created_at >= day_start,
        Operation.created_at < day_end,
    )
    count, total = (await session.execute(stmt)).one()
    return int(count), float(total)


def _add_cp(user: User, amount: float) -> None:
    user.cp_earned = round(user.cp_earned + amount, 2)
    user.cp_balance = round(user.cp_balance + amount, 2)


async def award_message_cp(
    session: AsyncSession,
    user: User,
    text: str,
    *,
    now: datetime | None = None,
) -> MessageReward | None:
    """Начисляет CP за текстовое сообщение. Возвращает None, если награды нет."""
    rules = await get_rules(session)
    if count_meaningful_chars(text) < rules.min_message_chars:
        return None

    now = now or utcnow()

    if user.last_paid_message_at is not None:
        cooldown = timedelta(seconds=rules.cooldown_seconds)
        if now - user.last_paid_message_at < cooldown:
            return None

    messages_today, cp_today = await _today_cp_stats(session, user, now)
    position = messages_today + 1

    reward = message_reward_for(position)
    if reward <= 0:
        return None

    reward = min(reward, rules.text_daily_cap - cp_today)
    if reward <= 0:
        return None

    reward = round(reward, 2)
    _add_cp(user, reward)
    user.last_paid_message_at = now
    user.last_seen_at = now

    session.add(
        Operation(
            user=user,
            kind=OperationKind.CP_MESSAGE,
            cp_amount=reward,
            comment=f"Сообщение №{position} за день",
            created_at=now,
        )
    )
    await session.flush()
    await recompute_active_score(session, user, now=now)

    return MessageReward(
        cp=reward,
        position=position,
        cp_today=round(cp_today + reward, 2),
        daily_cap=rules.text_daily_cap,
    )


async def _award_social_cp(
    session: AsyncSession,
    receiver: User,
    giver: User,
    amount: float,
    kind: OperationKind,
    *,
    now: datetime,
    chat_id: int | None,
    message_id: int | None,
    comment: str,
    rules: Rules | None = None,
) -> float:
    rules = rules or await get_rules(session)
    day_start, day_end = local_day_bounds_utc(now, settings.timezone)
    used = await _cp_sum(session, receiver.id, SOCIAL_KINDS, day_start, day_end)
    remaining = round(rules.social_daily_cap - used, 2)
    if remaining <= 0:
        return 0.0

    amount = round(min(amount, remaining), 2)
    if amount <= 0:
        return 0.0

    _add_cp(receiver, amount)
    session.add(
        Operation(
            user=receiver,
            source_user=giver,
            kind=kind,
            cp_amount=amount,
            chat_id=chat_id,
            message_id=message_id,
            comment=comment,
            created_at=now,
        )
    )
    return amount


async def award_reaction(
    session: AsyncSession,
    receiver: User,
    giver: User,
    *,
    chat_id: int | None,
    message_id: int | None,
    now: datetime | None = None,
) -> float:
    """+0.5 CP автору сообщения за полезную реакцию."""
    now = now or utcnow()
    if receiver.id == giver.id:
        return 0.0
    if await _already_awarded(
        session, OperationKind.CP_REACTION, giver.id, chat_id, message_id
    ):
        return 0.0

    rules = await get_rules(session)
    day_start, day_end = local_day_bounds_utc(now, settings.timezone)
    pair_used = await _cp_sum(
        session,
        receiver.id,
        (OperationKind.CP_REACTION,),
        day_start,
        day_end,
        source_user_id=giver.id,
    )
    if pair_used + REACTION_BONUS > rules.reaction_pair_cap + 1e-9:
        return 0.0

    return await _award_social_cp(
        session,
        receiver,
        giver,
        REACTION_BONUS,
        OperationKind.CP_REACTION,
        now=now,
        chat_id=chat_id,
        message_id=message_id,
        comment="Полезная реакция",
        rules=rules,
    )


async def award_thanks(
    session: AsyncSession,
    receiver: User,
    giver: User,
    *,
    chat_id: int | None,
    message_id: int | None,
    now: datetime | None = None,
) -> float:
    """+0.5 CP автору сообщения за /thanks (не более 2 раз в сутки на пару)."""
    now = now or utcnow()
    if receiver.id == giver.id:
        return 0.0
    if await _already_awarded(
        session, OperationKind.CP_THANKS, giver.id, chat_id, message_id
    ):
        return 0.0

    rules = await get_rules(session)
    day_start, day_end = local_day_bounds_utc(now, settings.timezone)
    pair_count = await _pair_count(
        session,
        receiver.id,
        giver.id,
        OperationKind.CP_THANKS,
        day_start,
        day_end,
    )
    if pair_count >= rules.thanks_pair_max:
        return 0.0

    return await _award_social_cp(
        session,
        receiver,
        giver,
        THANKS_BONUS,
        OperationKind.CP_THANKS,
        now=now,
        chat_id=chat_id,
        message_id=message_id,
        comment="Благодарность /thanks",
        rules=rules,
    )


async def get_today_stats(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> tuple[int, float]:
    """Возвращает (оплаченных сообщений сегодня, CP за текст сегодня)."""
    return await _today_cp_stats(session, user, now or utcnow())


async def get_window_totals(
    session: AsyncSession,
    user: User,
    start: datetime,
    end: datetime,
) -> tuple[float, float]:
    """Возвращает (заработано CP, заработано SP) за явное окно [start, end)."""
    cp = await _cp_sum(session, user.id, CP_EARN_KINDS, start, end)
    sp = float(
        await session.scalar(
            select(func.coalesce(func.sum(Operation.sp_amount), 0.0)).where(
                Operation.user_id == user.id,
                Operation.kind.in_(SP_EARN_KINDS),
                Operation.created_at >= start,
                Operation.created_at < end,
            )
        )
        or 0.0
    )
    return round(cp, 2), round(sp, 2)


async def get_window_totals_map(
    session: AsyncSession,
    start: datetime,
    end: datetime,
) -> dict[int, tuple[float, float]]:
    """CP/SP всех участников за окно: один запрос вместо N+1."""
    kinds = tuple(dict.fromkeys((*CP_EARN_KINDS, *SP_EARN_KINDS)))
    cp_values = {kind.value for kind in CP_EARN_KINDS}
    sp_values = {kind.value for kind in SP_EARN_KINDS}
    stmt = (
        select(
            Operation.user_id,
            Operation.kind,
            func.coalesce(func.sum(Operation.cp_amount), 0.0),
            func.coalesce(func.sum(Operation.sp_amount), 0.0),
        )
        .where(
            Operation.kind.in_(kinds),
            Operation.created_at >= start,
            Operation.created_at < end,
        )
        .group_by(Operation.user_id, Operation.kind)
    )
    totals: dict[int, list[float]] = {}
    for user_id, kind, cp, sp in (await session.execute(stmt)).all():
        bucket = totals.setdefault(int(user_id), [0.0, 0.0])
        if kind in cp_values:
            bucket[0] += float(cp or 0.0)
        if kind in sp_values:
            bucket[1] += float(sp or 0.0)
    return {user_id: (round(cp, 2), round(sp, 2)) for user_id, (cp, sp) in totals.items()}


async def get_activity_counts_map(
    session: AsyncSession,
    start: datetime,
    end: datetime,
) -> dict[int, tuple[int, int]]:
    """Число платных сообщений и реальных работ (SP_AWARD) за окно."""
    stmt = (
        select(Operation.user_id, Operation.kind, func.count(Operation.id))
        .where(
            Operation.kind.in_((OperationKind.CP_MESSAGE, OperationKind.SP_AWARD)),
            Operation.created_at >= start,
            Operation.created_at < end,
        )
        .group_by(Operation.user_id, Operation.kind)
    )
    counts: dict[int, list[int]] = {}
    for user_id, kind, count in (await session.execute(stmt)).all():
        bucket = counts.setdefault(int(user_id), [0, 0])
        if kind == OperationKind.CP_MESSAGE:
            bucket[0] += int(count or 0)
        else:
            bucket[1] += int(count or 0)
    return {user_id: (messages, works) for user_id, (messages, works) in counts.items()}


async def get_period_totals(
    session: AsyncSession,
    user: User,
    *,
    days: int | None = None,
    now: datetime | None = None,
) -> tuple[float, float]:
    """Возвращает (заработано CP, заработано SP) за последние N дней."""
    days = days or (await get_rules(session)).norm_days
    now = now or utcnow()
    return await get_window_totals(session, user, now - timedelta(days=days), now)
