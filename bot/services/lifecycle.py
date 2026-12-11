"""Жизненный цикл участника по активности.

Иммунитет новичка, предупреждение за низкую активность, апелляция, заморозка
и адаптация после неё. Бот никого не исключает сам: он только предупреждает
участника и передаёт кандидатов администраторам.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, settings
from bot.database.base import async_session_factory
from bot.database.models import User, utcnow
from bot.services.activity import ACTIVE_DAYS, activity_threshold, score_map
from bot.services.rules import Rules, get_rules
from bot.services.state import get_setting, set_setting
from bot.services.timeutils import to_local
from bot.services.users import is_frozen_now
from bot.ui import DIVIDER, hint, num, user_label

logger = logging.getLogger(__name__)

WARNING_DAYS = 7
FREEZE_MIN_DAYS = 7
FREEZE_MAX_DAYS = 14
FREEZE_COOLDOWN_DAYS = 60
ADAPTATION_DAYS = 7
LAST_CHECK_KEY = "activity_last_check_date"
_ACTIVITY_WAKE_SECONDS = 3600.0


@dataclass(slots=True)
class ActivityEntry:
    user: User
    score: float


@dataclass(slots=True)
class ActivityOverview:
    threshold: float
    n: int
    low: list[ActivityEntry] = field(default_factory=list)
    warned: list[ActivityEntry] = field(default_factory=list)
    appealed: list[ActivityEntry] = field(default_factory=list)
    candidates: list[ActivityEntry] = field(default_factory=list)
    paused: list[ActivityEntry] = field(default_factory=list)
    ok: int = 0


def is_admin_user(user: User) -> bool:
    return bool(user.is_admin or is_admin_id(user.tg_id))


def protection_reason(user: User, *, now: datetime, rules: Rules) -> str | None:
    """Почему участник временно не проверяется по активности."""
    if is_admin_user(user):
        return "admin"
    if user.immunity_until is not None and user.immunity_until > now:
        return "immunity"
    if is_frozen_now(user, now=now):
        return "freeze"
    if user.activity_grace_until is not None and user.activity_grace_until > now:
        return "adaptation"
    return None


def _clear_warning(user: User) -> None:
    user.activity_warning_at = None
    user.activity_warning_deadline = None
    user.activity_candidate_at = None


def _clear_appeal(user: User) -> None:
    user.appeal_requested_at = None
    user.appeal_text = None


async def collect_activity_overview(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> ActivityOverview:
    """Раскладывает участников по состояниям активности без побочных эффектов."""
    now = now or utcnow()
    rules = rules or await get_rules(session)
    n, threshold = await activity_threshold(session, now=now, rules=rules)
    scores = await score_map(session, now=now)
    users = (await session.scalars(select(User).order_by(User.id))).all()

    overview = ActivityOverview(threshold=threshold, n=n)
    for user in users:
        score = scores.get(user.id, 0.0)
        entry = ActivityEntry(user=user, score=score)
        reason = protection_reason(user, now=now, rules=rules)
        if reason is not None:
            if reason != "admin":
                overview.paused.append(entry)
            continue

        low = score + 1e-9 < threshold
        if user.activity_candidate_at is not None:
            if not low:
                overview.ok += 1
            elif user.appeal_requested_at is not None:
                overview.appealed.append(entry)
            else:
                overview.candidates.append(entry)
        elif user.activity_warning_at is not None:
            deadline = user.activity_warning_deadline
            if deadline is not None and deadline <= now:
                if not low:
                    overview.ok += 1
                elif user.appeal_requested_at is not None:
                    overview.appealed.append(entry)
                else:
                    overview.candidates.append(entry)
            else:
                overview.warned.append(entry)
        elif low:
            overview.low.append(entry)
        else:
            overview.ok += 1

    overview.low.sort(key=lambda item: (item.score, item.user.id))
    overview.warned.sort(key=lambda item: (item.score, item.user.id))
    overview.appealed.sort(key=lambda item: (item.score, item.user.id))
    overview.candidates.sort(key=lambda item: (item.score, item.user.id))
    overview.paused.sort(key=lambda item: (item.score, item.user.id))
    return overview


def _warning_text(score: float, threshold: float, *, now: datetime) -> str:
    deadline = now + timedelta(days=WARNING_DAYS)
    return "\n".join(
        [
            "📉 <b>Предупреждение о низкой активности</b>",
            DIVIDER,
            f"Активность за {ACTIVE_DAYS} дней: <b>{num(score)}</b> · порог <b>{num(threshold)}</b>",
            f"Даём <b>{WARNING_DAYS} дней</b> на восстановление до "
            f"<b>{to_local(deadline, settings.timezone):%d.%m.%Y}</b>.",
            "",
            "Что можно сделать:",
            "• вернуться к общению и/или опубликовать работу;",
            "• /appeal — апелляция, если была уважительная причина;",
            f"• /freeze — бесплатная заморозка на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней.",
            "",
            hint("Бот никого не исключает автоматически: решение принимает администрация."),
        ]
    )


def _candidate_user_text(score: float, threshold: float) -> str:
    return "\n".join(
        [
            "🚨 <b>Активность не восстановлена</b>",
            DIVIDER,
            f"Активность за {ACTIVE_DAYS} дней: <b>{num(score)}</b> · порог <b>{num(threshold)}</b>",
            f"Срок {WARNING_DAYS} дней истёк, вопрос передан администрации.",
            "",
            "Ты можешь подать /appeal или оформить /freeze.",
            hint("Исключение применяет человек-админ, а не бот."),
        ]
    )


def _candidate_admin_text(user: User, score: float, threshold: float) -> str:
    ref = f"@{user.username}" if user.username else f"id{user.tg_id}"
    return "\n".join(
        [
            "🚨 <b>Кандидат на исключение по активности</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)} · <code>{escape(ref)}</code>",
            f"📉 Активность {ACTIVE_DAYS}д: <b>{num(score)}</b> < T <b>{num(threshold)}</b>",
            f"⏳ Срок предупреждения ({WARNING_DAYS} дней) истёк.",
            "",
            "Решение за админом: /status, /forgive, /kick, /ban, /deluser.",
        ]
    )


async def _send(bot: Bot | None, tg_id: int, text: str) -> bool:
    if bot is None:
        return False
    try:
        await bot.send_message(tg_id, text)
        return True
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить сообщение %s: %s", tg_id, exc)
        return False
    except Exception:
        logger.exception("Не удалось отправить сообщение %s", tg_id)
        return False


async def _notify_admins(bot: Bot | None, text: str) -> int:
    if bot is None:
        return 0
    sent = 0
    for admin_id in dict.fromkeys((*settings.admin_ids, *settings.owner_ids)):
        if await _send(bot, admin_id, text):
            sent += 1
    return sent


async def run_activity_checks(
    session: AsyncSession,
    bot: Bot | None = None,
    *,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Один проход жизненного цикла. Возвращает (новых предупреждений, кандидатов)."""
    now = now or utcnow()
    rules = await get_rules(session)
    _, threshold = await activity_threshold(session, now=now, rules=rules)
    scores = await score_map(session, now=now)
    users = (await session.scalars(select(User).order_by(User.id))).all()

    warned = 0
    escalated = 0
    for user in users:
        score = scores.get(user.id, 0.0)
        reason = protection_reason(user, now=now, rules=rules)
        if reason is not None:
            # Защита снимает накопленное предупреждение, чтобы оно не «выстрелило»
            # сразу после окончания иммунитета или заморозки.
            if user.activity_warning_at is not None or user.activity_candidate_at is not None:
                _clear_warning(user)
                _clear_appeal(user)
            continue

        if user.activity_candidate_at is not None:
            if score + 1e-9 >= threshold:
                _clear_warning(user)
                _clear_appeal(user)
            continue

        if user.activity_warning_at is not None:
            deadline = user.activity_warning_deadline
            if score + 1e-9 >= threshold:
                _clear_warning(user)
                _clear_appeal(user)
                continue
            if deadline is not None and deadline <= now:
                # Пока админ не рассмотрел апелляцию, не передаём вопрос дальше.
                if user.appeal_requested_at is not None:
                    continue
                user.activity_candidate_at = now
                user.activity_warning_at = None
                user.activity_warning_deadline = None
                escalated += 1
                await _send(
                    bot,
                    user.tg_id,
                    _candidate_user_text(score, threshold),
                )
                await _notify_admins(
                    bot,
                    _candidate_admin_text(user, score, threshold),
                )
            continue

        if score + 1e-9 < threshold:
            user.activity_warning_at = now
            user.activity_warning_deadline = now + timedelta(days=WARNING_DAYS)
            warned += 1
            await _send(bot, user.tg_id, _warning_text(score, threshold, now=now))

    await set_setting(
        session,
        LAST_CHECK_KEY,
        to_local(now, settings.timezone).date().isoformat(),
    )
    await session.commit()
    return warned, escalated


async def run_daily_activity_check(
    session: AsyncSession,
    bot: Bot | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    """Запускает проверку не чаще одного раза в локальные сутки."""
    now = now or utcnow()
    today = to_local(now, settings.timezone).date().isoformat()
    if await get_setting(session, LAST_CHECK_KEY) == today:
        return False
    await run_activity_checks(session, bot, now=now)
    return True


async def activity_check_loop(bot: Bot) -> None:
    """Фоновая задача: раз в сутки проверяет активность и рассылает предупреждения."""
    while True:
        try:
            async with async_session_factory() as session:
                await run_daily_activity_check(session, bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Ошибка ежедневной проверки активности")
        await asyncio.sleep(_ACTIVITY_WAKE_SECONDS)


def freeze_days_left(user: User, *, now: datetime) -> int:
    if not user.freeze_used_at:
        return 0
    passed = (now - user.freeze_used_at).days
    return max(0, FREEZE_COOLDOWN_DAYS - passed)


def validate_freeze_days(days: int) -> None:
    if days < FREEZE_MIN_DAYS or days > FREEZE_MAX_DAYS:
        raise ValueError(
            f"Заморозка доступна на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней"
        )


async def freeze_user(
    session: AsyncSession,
    user: User,
    *,
    days: int,
    now: datetime | None = None,
    by_admin: bool = False,
) -> datetime:
    """Оформляет заморозку и продлевает защиту на дни адаптации."""
    now = now or utcnow()
    if not by_admin:
        validate_freeze_days(days)
        left = freeze_days_left(user, now=now)
        if left > 0:
            raise ValueError(
                f"Заморозка уже использовалась. Повторно можно через {left} дн."
            )
    if days < 1:
        raise ValueError("Срок заморозки должен быть положительным")
    if user.is_frozen and is_frozen_now(user, now=now):
        raise ValueError("Заморозка уже действует")

    user.is_frozen = True
    user.frozen_until = now + timedelta(days=days)
    if not by_admin:
        user.freeze_used_at = now
    user.activity_grace_until = user.frozen_until + timedelta(days=ADAPTATION_DAYS)
    _clear_warning(user)
    _clear_appeal(user)
    await session.flush()
    return user.frozen_until


async def unfreeze_user(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> None:
    """Снимает заморозку и даёт 7 дней адаптации."""
    now = now or utcnow()
    if not user.is_frozen:
        raise ValueError("Заморозка сейчас не активна")
    user.is_frozen = False
    user.frozen_until = None
    user.activity_grace_until = now + timedelta(days=ADAPTATION_DAYS)
    _clear_warning(user)
    _clear_appeal(user)
    await session.flush()


def _appeal_admin_text(user: User, text: str) -> str:
    ref = f"@{user.username}" if user.username else f"id{user.tg_id}"
    return "\n".join(
        [
            "📝 <b>Апелляция по активности</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)} · <code>{escape(ref)}</code>",
            f"💬 Причина: {escape(text.strip() or 'не указана')}",
            "",
            "Открыть карточку: /status. Простить: /forgive. Решение принимает админ.",
        ]
    )


async def submit_appeal(
    session: AsyncSession,
    user: User,
    text: str,
    bot: Bot | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Сохраняет апелляцию и уведомляет админов. Возвращает число доставок."""
    now = now or utcnow()
    if user.activity_warning_at is None and user.activity_candidate_at is None:
        raise ValueError("Сейчас нет предупреждения по активности — апелляция не нужна")
    if user.appeal_requested_at is not None:
        raise ValueError("Апелляция уже подана. Дождись ответа администрации")

    user.appeal_requested_at = now
    user.appeal_text = text.strip()[:1000] or None
    await session.flush()
    return await _notify_admins(bot, _appeal_admin_text(user, text))


async def forgive_user(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> bool:
    """Снимает предупреждение/кандидата и даёт 7 дней адаптации."""
    now = now or utcnow()
    had = (
        user.activity_warning_at is not None
        or user.activity_candidate_at is not None
        or user.appeal_requested_at is not None
    )
    _clear_warning(user)
    _clear_appeal(user)
    user.activity_grace_until = now + timedelta(days=ADAPTATION_DAYS)
    await session.flush()
    return had


def activity_status_lines(
    user: User,
    *,
    score: float,
    threshold: float,
    now: datetime,
) -> list[str]:
    """Строки состояния активности для профиля и карточки админа."""
    lines: list[str] = []
    if user.activity_candidate_at is not None:
        lines.append(
            "🚨 кандидат на исключение по активности "
            f"(с {to_local(user.activity_candidate_at, settings.timezone):%d.%m.%Y})"
        )
    elif user.activity_warning_at is not None:
        deadline = user.activity_warning_deadline
        if deadline is not None:
            lines.append(
                "📉 предупреждение по активности до "
                f"{to_local(deadline, settings.timezone):%d.%m.%Y}"
            )
    if user.appeal_requested_at is not None:
        lines.append(
            "📝 апелляция подана "
            f"{to_local(user.appeal_requested_at, settings.timezone):%d.%m.%Y}"
        )
    return lines
