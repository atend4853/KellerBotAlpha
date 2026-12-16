"""Жизненный цикл участника по активности.

Иммунитет новичка, предупреждение за низкую активность, апелляция, заморозка
и адаптация после неё. Шарки никого не исключает сам: он только предупреждает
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
from bot.services.first_work import (
    FIRST_WORK_DUE_DAYS,
    FIRST_WORK_GRACE_DAYS,
    SILENCE_DAYS,
)
from bot.services.rules import Rules, get_rules
from bot.services.state import get_setting, set_setting
from bot.services.timeutils import to_local
from bot.services.users import is_frozen_now
from bot.services.warns import expire_warn_appeals
from bot.ui import DIVIDER, hint, num, user_label

logger = logging.getLogger(__name__)

WARNING_DAYS = 14
FREEZE_MIN_DAYS = 7
FREEZE_MAX_DAYS = 14
FREEZE_COOLDOWN_DAYS = 60
ADAPTATION_DAYS = 7
LAST_CHECK_KEY = "activity_last_check_date"
LAST_CHECK_AT_KEY = "activity_last_check_at"
_ACTIVITY_WAKE_SECONDS = 3600.0
_DOWNTIME_GRACE = timedelta(hours=36)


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


@dataclass(slots=True)
class AdminWarning:
    """Новое предупреждение, для которого админам приходит дайджест."""
    user: User
    kind: str  # "activity" или "first_work"
    deadline: datetime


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


def _clear_first_work(user: User) -> None:
    user.first_work_reminded_at = None
    user.first_work_warning_at = None
    user.first_work_candidate_at = None


def _shift_first_work_timers(user: User, delta: timedelta) -> None:
    """Сдвигает дедлайны закона первой научной работы на delta."""
    if user.first_work_due_at is not None:
        user.first_work_due_at = user.first_work_due_at + delta
    if user.first_work_deadline is not None:
        user.first_work_deadline = user.first_work_deadline + delta


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _shift_deadlines_for_downtime(users: list[User], delta: timedelta) -> int:
    """Сдвигает активные дедлайны на время простоя Шарки."""
    if delta <= timedelta(0):
        return 0
    shifted = 0
    for user in users:
        touched = False
        if user.immunity_until is not None:
            user.immunity_until = user.immunity_until + delta
            touched = True
        if user.activity_grace_until is not None:
            user.activity_grace_until = user.activity_grace_until + delta
            touched = True
        if (
            user.activity_warning_deadline is not None
            and user.activity_candidate_at is None
            and user.appeal_requested_at is None
        ):
            user.activity_warning_deadline = user.activity_warning_deadline + delta
            touched = True
        if (
            user.first_work_due_at is not None
            and user.first_work_done_at is None
            and user.first_work_exempt_at is None
            and user.first_work_candidate_at is None
        ):
            # Сдвигаем только если ещё не кандидат; дедлайн предупреждения тоже.
            user.first_work_due_at = user.first_work_due_at + delta
            if user.first_work_deadline is not None:
                user.first_work_deadline = user.first_work_deadline + delta
            touched = True
        if touched:
            shifted += 1
    return shifted


def _reset_first_work(user: User, now: datetime) -> None:
    """Дает новую отсрочку закона первой работы (используется при /forgive)."""
    user.first_work_due_at = now + timedelta(days=FIRST_WORK_DUE_DAYS)
    user.first_work_deadline = user.first_work_due_at + timedelta(
        days=FIRST_WORK_GRACE_DAYS
    )
    _clear_first_work(user)


def _maybe_complete_first_work(user: User, now: datetime) -> bool:
    """Если у пользователя >= 3 SP, закрывает требование первой работы."""
    if user.first_work_done_at is None and user.sp_earned >= 3:
        user.first_work_done_at = now
        _clear_first_work(user)
        return True
    return False


def first_work_reminder_at(user: User) -> datetime | None:
    """Дата, с которой напоминание о первой работе становится due."""
    due = user.first_work_due_at
    if due is None:
        return None
    return due - timedelta(days=FIRST_WORK_DUE_DAYS - 21)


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
            "📉 <b>Норма активности не выполнена</b>",
            DIVIDER,
            f"Активность за {ACTIVE_DAYS} дней: <b>{num(score)}</b> · порог <b>{num(threshold)}</b>",
            f"Норма не выполнена. Срок до следующей проверки: <b>{to_local(deadline, settings.timezone):%d.%m.%Y}</b>.",
            "",
            "Что можно сделать:",
            "• вернуться к общению и/или опубликовать работу;",
            "• /appeal — апелляция по активности или на конкретный варн;",
            f"• /freeze — бесплатная заморозка на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней.",
            "",
            hint("Шарки никого не исключает автоматически: решение принимает администрация."),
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
            hint("Исключение применяет человек-админ, а не Шарки."),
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


def _first_work_reminder_text(user: User) -> str:
    return "\n".join(
        [
            "🔍 <b>Напоминание: первая научная работа</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)}",
            "Закон первой работы ещё не выполнен.",
            f"Нужно опубликовать работу на 3 SP до {to_local(user.first_work_due_at or utcnow(), settings.timezone):%d.%m.%Y}.",
            "",
            "Опубликованная работа считается: подпись на файле в научной теме с суммой SP >= 3.",
            hint("Шарки никого не исключает автоматически."),
        ]
    )


def _first_work_warning_text(user: User) -> str:
    deadline = to_local(user.first_work_deadline or utcnow(), settings.timezone)
    return "\n".join(
        [
            "⚠️ <b>Первая научная работа не выполнена</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)}",
            "Срок для первой работы ещё не наступил.",
            f"Контрольный срок: <b>{deadline:%d.%m.%Y}</b>.",
            "",
            "Опубликованная работа считается: подпись на файле в научной теме с суммой SP >= 3.",
            hint("Вопрос передан администрации: /status, /forgive, /kick, /ban."),
        ]
    )


def _first_work_candidate_admin_text(user: User) -> str:
    ref = f"@{user.username}" if user.username else f"id{user.tg_id}"
    return "\n".join(
        [
            "🚨 <b>Кандидат на первую работу</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)} · <code>{escape(ref)}</code>",
            "Первая работа не сдана: меньше 3 SP заработано за всё время.",
            "",
            "Решение за админом: /status, /forgive, /kick, /ban, /deluser.",
        ]
    )


def _silence_ping_text(user: User, threshold: float) -> str:
    score = user.active_score_14d
    return "\n".join(
        [
            "🔇 <b>Мягкое напоминание о тишине</b>",
            DIVIDER,
            f"👤 {user_label(user.full_name, user.username)}",
            f"Давно не было оплаченных сообщений. Активность за {ACTIVE_DAYS} дней: <b>{num(score)}</b> · порог <b>{num(threshold)}</b>.",
            "",
            "Если хочешь сохранить норму — напиши что-нибудь или опубликуй работу.",
            hint("Шарки не исключает автоматически."),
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
) -> list[AdminWarning]:
    """Один проход жизненного цикла. Возвращает новые предупреждения."""
    now = now or utcnow()
    rules = await get_rules(session)
    _, threshold = await activity_threshold(session, now=now, rules=rules)
    scores = await score_map(session, now=now)
    users = (await session.scalars(select(User).order_by(User.id))).all()

    warned: list[AdminWarning] = []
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
            warned.append(
                AdminWarning(
                    user=user,
                    kind="activity",
                    deadline=user.activity_warning_deadline,
                )
            )
            await _send(bot, user.tg_id, _warning_text(score, threshold, now=now))

    return warned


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

    last_at = _parse_dt(await get_setting(session, LAST_CHECK_AT_KEY))
    if last_at is not None:
        gap = now - last_at
        if gap > _DOWNTIME_GRACE:
            users = (await session.scalars(select(User).order_by(User.id))).all()
            _shift_deadlines_for_downtime(users, gap - timedelta(days=1))

    activity_warned = await run_activity_checks(session, bot, now=now)
    first_work_warned = await run_first_work_checks(session, bot, now=now)
    await run_silence_checks(session, bot, now=now)
    await expire_warn_appeals(session, now=now)
    all_warned = activity_warned + first_work_warned
    if all_warned:
        await send_admin_digest(bot, all_warned)
    await set_setting(
        session,
        LAST_CHECK_KEY,
        to_local(now, settings.timezone).date().isoformat(),
    )
    await set_setting(session, LAST_CHECK_AT_KEY, now.isoformat(sep=" "))
    await session.commit()
    return True


async def send_admin_digest(bot: Bot | None, warnings: list[AdminWarning]) -> int:
    """Отправляет админам дайджест новых предупреждений."""
    if not warnings or bot is None:
        return 0
    lines = ["📉 <b>Новые предупреждения</b>", DIVIDER]
    for warning in warnings:
        user = warning.user
        if warning.kind == "activity":
            line = (
                f"• {user_label(user.full_name, user.username)} — "
                f"активность <b>{num(user.active_score_14d)}</b> < T, "
                f"срок до {to_local(warning.deadline, settings.timezone):%d.%m.%Y}"
            )
        else:
            line = (
                f"• {user_label(user.full_name, user.username)} — "
                f"первая работа не сдана, "
                f"срок до {to_local(warning.deadline, settings.timezone):%d.%m.%Y}"
            )
        lines.append(line)
    text = "\n".join(lines)
    sent = 0
    for admin_id in dict.fromkeys((*settings.admin_ids, *settings.owner_ids)):
        if await _send(bot, admin_id, text):
            sent += 1
    return sent


async def run_first_work_checks(
    session: AsyncSession,
    bot: Bot | None = None,
    *,
    now: datetime | None = None,
) -> list[AdminWarning]:
    """Проверяет закон первой научной работы. Возвращает предупреждения для админов."""
    now = now or utcnow()
    rules = await get_rules(session)
    users = (await session.scalars(select(User).order_by(User.id))).all()
    warned: list[AdminWarning] = []

    for user in users:
        if _maybe_complete_first_work(user, now):
            continue
        if user.first_work_done_at is not None or user.first_work_exempt_at is not None:
            continue
        if is_admin_user(user):
            continue
        if protection_reason(user, now=now, rules=rules) is not None:
            continue
        if user.activity_candidate_at is not None:
            # Уже кандидат по активности — не дублируем сигнал.
            continue
        due = user.first_work_due_at
        if due is None:
            continue
        # Напоминание (21-й день)
        if user.first_work_reminded_at is None:
            reminder_due = first_work_reminder_at(user)
            if reminder_due is not None and now >= reminder_due:
                user.first_work_reminded_at = now
                await _send(bot, user.tg_id, _first_work_reminder_text(user))
        # Предупреждение (30-й день)
        if user.first_work_warning_at is None and now >= due:
            user.first_work_warning_at = now
            deadline = user.first_work_deadline or now
            warned.append(
                AdminWarning(
                    user=user,
                    kind="first_work",
                    deadline=deadline,
                )
            )
            await _send(bot, user.tg_id, _first_work_warning_text(user))
        # Кандидат (37-й день)
        if (
            user.first_work_candidate_at is None
            and user.first_work_deadline is not None
            and now >= user.first_work_deadline
        ):
            user.first_work_candidate_at = now
            await _notify_admins(bot, _first_work_candidate_admin_text(user))
    return warned


async def run_silence_checks(
    session: AsyncSession,
    bot: Bot | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Мягкий пинг тишины: 6 дней без оплаченных сообщений. Возвращает число пингов."""
    now = now or utcnow()
    rules = await get_rules(session)
    _, threshold = await activity_threshold(session, now=now, rules=rules)
    users = (await session.scalars(select(User).order_by(User.id))).all()
    pinged = 0

    for user in users:
        if is_admin_user(user):
            continue
        if protection_reason(user, now=now, rules=rules) is not None:
            continue
        if (
            user.activity_warning_at is not None
            or user.activity_candidate_at is not None
            or user.first_work_warning_at is not None
            or user.first_work_candidate_at is not None
        ):
            continue
        if user.appeal_requested_at is not None:
            continue
        if user.last_seen_at is not None and user.last_seen_at < now - timedelta(days=30):
            continue
        last_active = user.last_paid_message_at or user.first_seen_at
        if (now - last_active).days < SILENCE_DAYS:
            continue
        if user.silence_ping_at is not None and user.silence_ping_at >= last_active:
            continue
        await _send(bot, user.tg_id, _silence_ping_text(user, threshold))
        user.silence_ping_at = now
        pinged += 1
    return pinged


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
    # Сдвигаем таймеры закона первой научной работы на срок заморозки + адаптация.
    _shift_first_work_timers(user, timedelta(days=days + ADAPTATION_DAYS))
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
    had_first = (
        user.first_work_warning_at is not None
        or user.first_work_candidate_at is not None
    )
    _clear_warning(user)
    _clear_appeal(user)
    if had_first:
        _reset_first_work(user, now)
    user.activity_grace_until = now + timedelta(days=ADAPTATION_DAYS)
    await session.flush()
    return had or had_first


def next_check_at(user: User, *, now: datetime) -> datetime:
    """Дата следующей проверки: ближайший будущий дедлайн или завтра."""
    deadlines = [
        d
        for d in (user.activity_warning_deadline, user.first_work_deadline)
        if d is not None and d > now
    ]
    if not deadlines:
        return now + timedelta(days=1)
    return min(deadlines)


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
    if user.first_work_done_at is not None:
        lines.append("✅ первая научная работа закрыта")
    if user.first_work_candidate_at is not None:
        lines.append(
            "🚨 кандидат на первую работу "
            f"(с {to_local(user.first_work_candidate_at, settings.timezone):%d.%m.%Y})"
        )
    elif user.first_work_warning_at is not None:
        deadline = user.first_work_deadline
        if deadline is not None:
            lines.append(
                "📉 предупреждение о первой работе до "
                f"{to_local(deadline, settings.timezone):%d.%m.%Y}"
            )
    elif user.first_work_due_at is not None and user.first_work_reminded_at is None:
        lines.append(
            "⏳ первая работа: напоминание к "
            f"{to_local(first_work_reminder_at(user) or utcnow(), settings.timezone):%d.%m.%Y}, "
            f"срок {to_local(user.first_work_deadline or utcnow(), settings.timezone):%d.%m.%Y}"
        )
    lines.append(
        f"📅 следующая проверка: {to_local(next_check_at(user, now=now), settings.timezone):%d.%m.%Y}"
    )
    return lines
