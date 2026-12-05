"""Варны с сроком действия и список кандидатов на исключение."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import (
    Operation,
    OperationKind,
    User,
    WarnRecord,
    utcnow,
)

WARN_LIMIT = 3
WARN_LIFETIME = timedelta(days=settings.warn_lifetime_days)


@dataclass(frozen=True, slots=True)
class WarnResult:
    before: int
    after: int
    crossed: bool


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
    now: datetime | None = None,
) -> WarnResult:
    now = now or utcnow()
    before = await sync_warn_count(session, target, now=now)
    active = await _active_records(session, target.id, now)
    if active:
        newest = max(active, key=lambda record: (record.created_at, record.id))
        newest.revoked_at = now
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
