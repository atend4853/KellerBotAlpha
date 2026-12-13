"""Поиск, регистрация и удаление участников."""

from __future__ import annotations

from datetime import datetime, timedelta

from aiogram.types import User as TelegramUser
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id
from bot.database.models import ChatMessage, Operation, User, WarnRecord, utcnow
from bot.services.first_work import FIRST_WORK_DUE_DAYS, FIRST_WORK_GRACE_DAYS
from bot.services.rules import get_rules


def is_frozen_now(user: User, *, now: datetime | None = None) -> bool:
    """Заморожен ли участник сейчас: флаг учитывает срок окончания.

    Заморозка без даты считается бессрочной.
    """
    if not user.is_frozen:
        return False
    if user.frozen_until is None:
        return True
    return user.frozen_until > (now or utcnow())


async def get_or_create_user(
    session: AsyncSession,
    tg_user: TelegramUser,
) -> tuple[User, bool]:
    """Возвращает пару (пользователь, создан_ли_сейчас)."""
    user = await session.scalar(select(User).where(User.tg_id == tg_user.id))
    rules = await get_rules(session)
    now = utcnow()

    if user is not None:
        user.username = tg_user.username
        user.full_name = tg_user.full_name
        user.last_seen_at = now
        user.is_admin = is_admin_id(tg_user.id)
        # Срок заморозки вышел — снимаем флаг, чтобы он не висел вечно.
        if user.is_frozen and user.frozen_until is not None and user.frozen_until <= now:
            user.is_frozen = False
            user.frozen_until = None
        # Пользователь без таймера закона первой раШарки: выставляем его
        # для обычных участников (админы всегда исключены).
        if not user.is_admin and user.first_work_due_at is None and user.first_work_exempt_at is None:
            user.first_work_due_at = user.first_seen_at + timedelta(days=FIRST_WORK_DUE_DAYS)
            user.first_work_deadline = user.first_work_due_at + timedelta(days=FIRST_WORK_GRACE_DAYS)
        return user, False

    user = User(
        tg_id=tg_user.id,
        username=tg_user.username,
        full_name=tg_user.full_name,
        is_admin=is_admin_id(tg_user.id),
        first_seen_at=now,
        last_seen_at=now,
        immunity_until=now + timedelta(days=rules.immunity_days),
    )
    if is_admin_id(tg_user.id):
        user.first_work_exempt_at = now
    else:
        user.first_work_due_at = now + timedelta(days=FIRST_WORK_DUE_DAYS)
        user.first_work_deadline = user.first_work_due_at + timedelta(
            days=FIRST_WORK_GRACE_DAYS
        )
    session.add(user)
    await session.flush()
    return user, True


async def delete_user(session: AsyncSession, user: User) -> None:
    """Удаляет профиль и все связанные записи, не оставляя сирот.

    SQLite не всегда проверяет FOREIGN KEY, поэтому чистим вручную.
    """
    user_id = user.id
    await session.execute(delete(WarnRecord).where(WarnRecord.user_id == user_id))
    await session.execute(
        update(WarnRecord)
        .where(WarnRecord.source_user_id == user_id)
        .values(source_user_id=None)
    )
    await session.execute(delete(Operation).where(Operation.user_id == user_id))
    await session.execute(
        update(Operation)
        .where(Operation.source_user_id == user_id)
        .values(source_user_id=None)
    )
    await session.execute(delete(ChatMessage).where(ChatMessage.user_id == user_id))
    await session.delete(user)
