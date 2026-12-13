"""Ручной отчёт администраторам по активности участников.

Периодных норм CP/SP больше нет: единственная норма — Active_Score_14d.
Отчёт показывает порог, состояния жизненного цикла и визуальный баланс SP/CP.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import User, utcnow
from bot.services.activity import ACTIVE_DAYS, score_map
from bot.services.lifecycle import (
    ActivityEntry,
    ActivityOverview,
    collect_activity_overview,
    is_admin_user,
)
from bot.services.rules import Rules, get_rules
from bot.services.timeutils import to_local
from bot.ui import DIVIDER, hint, num, ratio_indicator, user_label

MAX_MESSAGE_LENGTH = 3800


@dataclass(slots=True)
class FirstWorkStats:
    reminded: int = 0
    warned: int = 0
    candidates: int = 0
    done: int = 0


@dataclass(slots=True)
class ActivityReport:
    overview: ActivityOverview
    admins: list[ActivityEntry]
    total: int
    manual_t: bool
    first_work: FirstWorkStats = field(default_factory=FirstWorkStats)
    silence_pinged: int = 0


def _entry_line(entry: ActivityEntry) -> str:
    user = entry.user
    return (
        f"• {user_label(user.full_name, user.username)} — "
        f"акт. <b>{num(entry.score)}</b> · "
        f"{ratio_indicator(user.cp_earned, user.sp_earned)}"
    )


def _split_into_messages(header: str, lines: list[str]) -> list[str]:
    messages: list[str] = []
    current = header
    for line in lines:
        if len(current) + len(line) + 1 > MAX_MESSAGE_LENGTH:
            messages.append(current)
            current = (
                f"📊 <b>Отчёт по активности</b> (продолжение)\n{DIVIDER}\n" + line
            )
        else:
            current = f"{current}\n{line}".rstrip()
    messages.append(current)
    return messages


async def collect_activity_report(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> ActivityReport:
    """Собирает срез активности: без периодных норм и автоконвертации."""
    now = now or utcnow()
    rules = rules or await get_rules(session)
    overview = await collect_activity_overview(session, now=now, rules=rules)
    scores = await score_map(session, now=now)
    users = (await session.scalars(select(User).order_by(User.id))).all()

    admins = [
        ActivityEntry(user=user, score=scores.get(user.id, 0.0))
        for user in users
        if is_admin_user(user)
    ]
    admins.sort(key=lambda item: (item.score, item.user.id))

    first_work = FirstWorkStats()
    silence_pinged = 0
    for user in users:
        if user.first_work_done_at is not None:
            first_work.done += 1
        elif user.first_work_exempt_at is None:
            if user.first_work_reminded_at is not None:
                first_work.reminded += 1
            if user.first_work_warning_at is not None:
                first_work.warned += 1
            if user.first_work_candidate_at is not None:
                first_work.candidates += 1
        if user.silence_ping_at is not None:
            silence_pinged += 1

    return ActivityReport(
        overview=overview,
        admins=admins,
        total=len(users),
        manual_t=rules.activity_t > 0,
        first_work=first_work,
        silence_pinged=silence_pinged,
    )


def format_activity_report(report: ActivityReport) -> list[str]:
    overview = report.overview
    mode = "вручную" if report.manual_t else "авто по медиане"
    header = "\n".join(
        [
            "📊 <b>Отчёт по активности</b>",
            DIVIDER,
            f"👥 Участников: <b>{report.total}</b> · в расчёте N <b>{overview.n}</b>",
            f"🎯 Порог T: <b>{num(overview.threshold)}</b> ({mode}), окно {ACTIVE_DAYS} дн.",
            (
                f"🔴 кандидаты {len(overview.candidates)} · "
                f"📉 предупреждены {len(overview.warned)} · "
                f"📝 апелляции {len(overview.appealed)} · "
                f"🟠 ниже порога {len(overview.low)} · "
                f"⏸ пауза {len(overview.paused)} · "
                f"✅ норма {overview.ok}"
            ),
        ]
    )

    has_activity = bool(
        overview.candidates or overview.warned or overview.appealed or overview.low
    )
    has_first_work = (
        report.first_work.reminded
        or report.first_work.warned
        or report.first_work.candidates
        or report.first_work.done
    )
    if not has_activity and not has_first_work and report.silence_pinged == 0:
        return [
            header
            + "\n\n🌱 Сейчас нет участников ниже порога активности."
        ]

    lines: list[str] = []
    if overview.candidates:
        lines += ["", f"🔴 <b>Кандидаты на исключение</b> ({len(overview.candidates)})"]
        lines += [_entry_line(entry) for entry in overview.candidates]
    if overview.appealed:
        lines += ["", f"📝 <b>Апелляции на рассмотрении</b> ({len(overview.appealed)})"]
        lines += [_entry_line(entry) for entry in overview.appealed]
    if overview.warned:
        lines += ["", f"📉 <b>На восстановлении</b> ({len(overview.warned)})"]
        for entry in overview.warned:
            line = _entry_line(entry)
            deadline = entry.user.activity_warning_deadline
            if deadline is not None:
                line += (
                    " · до "
                    f"{to_local(deadline, settings.timezone):%d.%m.%Y}"
                )
            lines.append(line)
    if overview.low:
        lines += ["", f"🟠 <b>Ниже порога, ещё без предупреждения</b> ({len(overview.low)})"]
        lines += [_entry_line(entry) for entry in overview.low]

    if (
        report.first_work.reminded
        or report.first_work.warned
        or report.first_work.candidates
        or report.first_work.done
    ):
        lines += ["", "🧪 <b>Первая раШарки</b>"]
        if report.first_work.reminded:
            lines.append(f"⏳ напоминания: {report.first_work.reminded}")
        if report.first_work.warned:
            lines.append(f"📉 предупреждения: {report.first_work.warned}")
        if report.first_work.candidates:
            lines.append(f"🚨 кандидаты: {report.first_work.candidates}")
        if report.first_work.done:
            lines.append(f"✅ закрыто: {report.first_work.done}")
    if report.silence_pinged:
        lines.append(f"🔇 мягкие пинги тишины: {report.silence_pinged}")

    lines += ["", f"✅ <b>В норме:</b> {overview.ok}"]
    if overview.paused:
        lines.append(
            f"⏸ <b>На паузе:</b> {len(overview.paused)} (иммунитет/заморозка/адаптация)"
        )
    if report.admins:
        lines += [
            "",
            "👑 <b>Администрация</b> (не проверяется, но входит в N и медиану)",
            *[_entry_line(entry) for entry in report.admins],
        ]

    lines += [
        "",
        hint(
            "Шарки только предупреждает участника и передаёт кандидатов админам. "
            "Кик, бан и варны применяет человек."
        ),
    ]
    return _split_into_messages(header, lines)


async def build_activity_report(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> list[str]:
    """Формирует одно или несколько сообщений с ручным отчётом."""
    report = await collect_activity_report(session, now=now, rules=rules)
    return format_activity_report(report)
