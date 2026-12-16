"""Варны со сроком действия, апелляции и список кандидатов на исключение."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape

from aiogram import Bot
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import (
    Operation,
    OperationKind,
    User,
    WarnRecord,
    utcnow,
)
from bot.keyboards import warn_appeal_actions
from bot.services.notify import send_to_admins
from bot.services.timeutils import to_local
from bot.ui import DIVIDER, user_label

WARN_LIMIT = 3
WARN_LIFETIME = timedelta(days=settings.warn_lifetime_days)

# Статусы апелляции на конкретный варн.
APPEAL_PENDING = "pending"
APPEAL_ACCEPTED = "accepted"
APPEAL_DECLINED = "declined"
APPEAL_EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class WarnResult:
    before: int
    after: int
    crossed: bool


@dataclass(frozen=True, slots=True)
class WarnAppeal:
    """Апелляция вместе с участником, который её подал."""

    record: WarnRecord
    user: User


def crossed_limit(before: int, after: int) -> bool:
    """Истина, когда активных варнов стало больше порога впервые."""
    return before <= WARN_LIMIT < after


async def active_warn_map(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[int, int]:
    """Активные варны всех участников одним запросом."""
    now = now or utcnow()
    stmt = (
        select(WarnRecord.user_id, func.count(WarnRecord.id))
        .where(
            WarnRecord.revoked_at.is_(None),
            WarnRecord.expires_at > now,
        )
        .group_by(WarnRecord.user_id)
    )
    return {int(user_id): int(count) for user_id, count in (await session.execute(stmt)).all()}


async def _active_records(
    session: AsyncSession,
    user_id: int,
    now: datetime,
) -> list[WarnRecord]:
    return list(
        (
            await session.scalars(
                select(WarnRecord)
                .where(
                    WarnRecord.user_id == user_id,
                    WarnRecord.revoked_at.is_(None),
                    WarnRecord.expires_at > now,
                )
                .order_by(WarnRecord.created_at, WarnRecord.id)
            )
        ).all()
    )


async def active_warn_records(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> list[WarnRecord]:
    """Активные варны участника в порядке выдачи."""
    return await _active_records(session, user.id, now or utcnow())


async def sync_warn_count(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> int:
    """Пересчитывает активные варны и обновляет кэш в профиле."""
    now = now or utcnow()
    active = await _active_records(session, user.id, now)
    user.warn_count = len(active)
    if active:
        newest = max(active, key=lambda record: (record.created_at, record.id))
        user.warning_started_at = newest.created_at
        user.warning_reason = newest.reason
    else:
        user.warning_started_at = None
        user.warning_reason = None
    await session.flush()
    return len(active)


async def pending_warn_appeals(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[WarnAppeal]:
    """Все апелляции на варны, ожидающие решения админа."""
    now = now or utcnow()
    rows = (
        await session.execute(
            select(WarnRecord, User)
            .join(User, User.id == WarnRecord.user_id)
            .where(
                WarnRecord.appeal_status == APPEAL_PENDING,
                WarnRecord.revoked_at.is_(None),
                WarnRecord.expires_at > now,
            )
            .order_by(WarnRecord.appeal_requested_at, WarnRecord.id)
        )
    ).all()
    return [WarnAppeal(record=record, user=user) for record, user in rows]


async def pending_warn_appeals_for_user(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> list[WarnRecord]:
    """Активные апелляции конкретного участника."""
    now = now or utcnow()
    return list(
        (
            await session.scalars(
                select(WarnRecord)
                .where(
                    WarnRecord.user_id == user.id,
                    WarnRecord.appeal_status == APPEAL_PENDING,
                    WarnRecord.revoked_at.is_(None),
                    WarnRecord.expires_at > now,
                )
                .order_by(WarnRecord.appeal_requested_at, WarnRecord.id)
            )
        ).all()
    )


def _resolve_appeal(
    record: WarnRecord,
    *,
    status: str,
    actor_id: int | None,
    now: datetime,
) -> None:
    record.appeal_status = status
    record.appeal_resolved_at = now
    record.appeal_resolved_by_id = actor_id


def warn_appeal_admin_text(user: User, record: WarnRecord) -> str:
    """Текст уведомления админам о новой апелляции на варн."""
    ref = f"@{user.username}" if user.username else f"id{user.tg_id}"
    created = to_local(record.created_at, settings.timezone)
    expires = to_local(record.expires_at, settings.timezone)
    reason = escape((record.reason or "не указана").strip())
    appeal = escape((record.appeal_text or "не указана").strip())
    return "\n".join(
        [
            "📝 <b>Апелляция на варн</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)} · <code>{escape(ref)}</code>",
            f"⚠️ Варн <code>#{record.id}</code> от {created:%d.%m.%Y} · до {expires:%d.%m.%Y}",
            f"📝 Причина варна: {reason}",
            f"💬 Апелляция: {appeal}",
            "",
            "Решение за админом: снять варн или отклонить апелляцию.",
        ]
    )


async def submit_warn_appeal(
    session: AsyncSession,
    *,
    target: User,
    warn_id: int,
    text: str,
    bot: Bot | None = None,
    now: datetime | None = None,
) -> tuple[WarnRecord, int]:
    """Сохраняет апелляцию на варн и уведомляет админов.

    Возвращает запись варна и число доставленных уведомлений.
    """
    now = now or utcnow()
    record = await session.get(WarnRecord, warn_id)
    if record is None or record.user_id != target.id:
        raise ValueError("Варн не найден")
    if record.revoked_at is not None or record.expires_at <= now:
        raise ValueError("Этот варн уже неактивен")
    if record.appeal_status == APPEAL_PENDING:
        raise ValueError("Апелляция на этот варн уже подана")
    if record.appeal_requested_at is not None:
        raise ValueError("Апелляция на этот варн уже рассмотрена")

    cleaned = text.strip()
    if len(cleaned) < 5:
        raise ValueError("Опиши причину хотя бы одним предложением")

    record.appeal_text = cleaned[:1000]
    record.appeal_requested_at = now
    record.appeal_resolved_at = None
    record.appeal_resolved_by_id = None
    record.appeal_status = APPEAL_PENDING
    await session.flush()

    delivered = await send_to_admins(
        bot,
        warn_appeal_admin_text(target, record),
        markup=warn_appeal_actions(record.id),
    )
    return record, delivered


async def decline_warn_appeal(
    session: AsyncSession,
    *,
    record: WarnRecord,
    actor: User,
    now: datetime | None = None,
) -> None:
    """Закрывает апелляцию без снятия варна."""
    now = now or utcnow()
    if record.appeal_status != APPEAL_PENDING:
        raise ValueError("Активной апелляции на этот варн нет")
    _resolve_appeal(record, status=APPEAL_DECLINED, actor_id=actor.id, now=now)
    await session.flush()


async def expire_warn_appeals(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Помечает апелляции на истёкшие варны как expired."""
    now = now or utcnow()
    result = await session.execute(
        update(WarnRecord)
        .where(
            WarnRecord.appeal_status == APPEAL_PENDING,
            WarnRecord.expires_at <= now,
        )
        .values(appeal_status=APPEAL_EXPIRED, appeal_resolved_at=now)
    )
    return int(result.rowcount or 0)


def _log_change(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    kind: OperationKind,
    before: int,
    after: int,
    reason: str,
    now: datetime,
) -> None:
    note = reason.strip() or f"Варны: {before} → {after}"
    session.add(
        Operation(
            user_id=target.id,
            source_user_id=actor.id,
            kind=kind,
            chat_id=None,
            message_id=None,
            comment=note,
            created_at=now,
        )
    )


def _make_record(
    target: User,
    actor: User,
    reason: str,
    now: datetime,
) -> WarnRecord:
    return WarnRecord(
        user_id=target.id,
        source_user_id=actor.id,
        reason=reason.strip() or None,
        created_at=now,
        expires_at=now + WARN_LIFETIME,
    )


async def add_warn(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    reason: str = "",
    now: datetime | None = None,
) -> WarnResult:
    now = now or utcnow()
    before = await sync_warn_count(session, target, now=now)
    session.add(_make_record(target, actor, reason, now))
    await session.flush()
    after = await sync_warn_count(session, target, now=now)
    _log_change(
        session,
        target=target,
        actor=actor,
        kind=OperationKind.WARN,
        before=before,
        after=after,
        reason=reason,
        now=now,
    )
    return WarnResult(before=before, after=after, crossed=crossed_limit(before, after))


async def revoke_warn(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    warn_id: int | None = None,
    now: datetime | None = None,
) -> WarnResult:
    """Снимает конкретный активный варн или самый свежий."""
    now = now or utcnow()
    before = await sync_warn_count(session, target, now=now)
    active = await _active_records(session, target.id, now)
    record: WarnRecord | None = None
    if warn_id is not None:
        record = next((item for item in active if item.id == warn_id), None)
        if record is None:
            raise ValueError("Активный варн не найден")
    elif active:
        record = max(active, key=lambda item: (item.created_at, item.id))

    if record is not None:
        record.revoked_at = now
        if record.appeal_status == APPEAL_PENDING:
            _resolve_appeal(record, status=APPEAL_ACCEPTED, actor_id=actor.id, now=now)
        await session.flush()
    after = await sync_warn_count(session, target, now=now)
    if after != before:
        _log_change(
            session,
            target=target,
            actor=actor,
            kind=OperationKind.UNWARN,
            before=before,
            after=after,
            reason="Варн снят",
            now=now,
        )
    return WarnResult(before=before, after=after, crossed=False)


async def set_warns(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    count: int,
    reason: str = "",
    now: datetime | None = None,
) -> WarnResult:
    """Приводит число активных варнов к точному значению."""
    now = now or utcnow()
    before = await sync_warn_count(session, target, now=now)
    after_requested = max(0, count)

    if after_requested > before:
        for _ in range(after_requested - before):
            session.add(_make_record(target, actor, reason, now))
    elif after_requested < before:
        active = await _active_records(session, target.id, now)
        active.sort(key=lambda record: (record.created_at, record.id), reverse=True)
        for record in active[: before - after_requested]:
            record.revoked_at = now
            if record.appeal_status == APPEAL_PENDING:
                _resolve_appeal(record, status=APPEAL_ACCEPTED, actor_id=actor.id, now=now)

    await session.flush()
    after = await sync_warn_count(session, target, now=now)
    if after != before:
        _log_change(
            session,
            target=target,
            actor=actor,
            kind=OperationKind.WARN if after > before else OperationKind.UNWARN,
            before=before,
            after=after,
            reason=reason,
            now=now,
        )
    return WarnResult(before=before, after=after, crossed=crossed_limit(before, after))


async def clear_warns(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    now: datetime | None = None,
) -> WarnResult:
    """Снимает все активные варны (явная альтернатива «помилованию»)."""
    return await set_warns(session, target=target, actor=actor, count=0, now=now)


async def exclusion_candidates(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[User]:
    """Участники, у которых больше трёх активных варнов."""
    now = now or utcnow()
    candidates: list[User] = []
    for user in (await session.scalars(select(User).order_by(User.id))).all():
        count = await sync_warn_count(session, user, now=now)
        if count > WARN_LIMIT:
            candidates.append(user)
    await session.commit()
    candidates.sort(key=lambda user: (-user.warn_count, user.id))
    return candidates
