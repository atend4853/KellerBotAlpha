"""Отчёт админам: балансовая норма CP/SP, активность и риск выбывания."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from html import escape

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, settings
from bot.database.base import async_session_factory
from bot.database.models import User, utcnow
from bot.services.activity import activity_threshold, score_map
from bot.services.economy import (
    balance_ratio,
    get_activity_counts_map,
    get_window_totals_map,
    norm_component,
)
from bot.services.exchange import run_auto_convert
from bot.services.periods import (
    Window,
    completed_window,
    previous_window,
    report_due,
)
from bot.services.rules import Rules, get_rules
from bot.services.state import get_setting, set_setting
from bot.services.timeutils import next_report_run, to_local
from bot.services.users import is_frozen_now
from bot.services.warns import WARN_LIMIT, active_warn_map
from bot.ui import DIVIDER, hint, num, user_label

logger = logging.getLogger(__name__)

LAST_REPORT_KEY = "report_last_date"
MAX_MESSAGE_LENGTH = 3800


@dataclass(slots=True)
class ReportEntry:
    user: User
    cp: float
    sp: float
    cp_ratio: float
    sp_ratio: float
    ratio: float
    prev_ratio: float
    score: float
    warns: int
    messages: int
    works: int
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PeriodReport:
    window: Window
    prev_window: Window
    rules: Rules
    activity_t: float
    candidates: list[ReportEntry]
    risk: list[ReportEntry]
    watch: list[ReportEntry]
    ok: list[ReportEntry]
    paused: list[ReportEntry]
    admins: list[ReportEntry]


def _percent(value: float) -> str:
    return f"{value * 100:.0f}%"


def _entry_line(entry: ReportEntry, rules: Rules) -> str:
    parts = [
        user_label(entry.user.full_name, entry.user.username),
        f"CP {num(entry.cp)}/{num(rules.cp_norm)}",
        f"SP {num(entry.sp)}/{num(rules.sp_norm)}",
        f"баланс {_percent(entry.ratio)}",
        f"акт. {num(entry.score)}",
    ]
    if entry.warns:
        parts.append(f"⚠️ {entry.warns}")
    line = "• " + " · ".join(parts)
    if entry.reasons:
        line += "\n   ↳ " + escape("; ".join(entry.reasons))
    return line


async def collect_period_report(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> PeriodReport:
    """Собирает завершённый период и раскладывает участников по категориям."""
    now = now or utcnow()
    rules = rules or await get_rules(session)
    window = await completed_window(
        session,
        now=now,
        interval=rules.norm_days,
        tz_name=settings.timezone,
    )
    prev_window = previous_window(window, rules.norm_days, settings.timezone)

    totals = await get_window_totals_map(session, window.start, window.end)
    prev_totals = await get_window_totals_map(
        session, prev_window.start, prev_window.end
    )
    counts = await get_activity_counts_map(session, window.start, window.end)
    scores = await score_map(session, now=now)
    warns = await active_warn_map(session, now=now)
    _, activity_t = await activity_threshold(session, now=now, rules=rules)

    users = (await session.scalars(select(User).order_by(User.id))).all()
    candidates: list[ReportEntry] = []
    risk: list[ReportEntry] = []
    watch: list[ReportEntry] = []
    ok: list[ReportEntry] = []
    paused: list[ReportEntry] = []
    admins: list[ReportEntry] = []

    for user in users:
        cp, sp = totals.get(user.id, (0.0, 0.0))
        prev_cp, prev_sp = prev_totals.get(user.id, (0.0, 0.0))
        cp_ratio = norm_component(cp, rules.cp_norm)
        sp_ratio = norm_component(sp, rules.sp_norm)
        ratio = cp_ratio + sp_ratio
        prev_ratio = balance_ratio(prev_cp, prev_sp, rules.cp_norm, rules.sp_norm)
        score = scores.get(user.id, 0.0)
        warn_count = warns.get(user.id, 0)
        messages, works = counts.get(user.id, (0, 0))

        entry = ReportEntry(
            user=user,
            cp=cp,
            sp=sp,
            cp_ratio=cp_ratio,
            sp_ratio=sp_ratio,
            ratio=ratio,
            prev_ratio=prev_ratio,
            score=score,
            warns=warn_count,
            messages=messages,
            works=works,
        )

        too_many_warns = warn_count > WARN_LIMIT
        two_periods = (
            ratio + 1e-9 < rules.balance_threshold
            and prev_ratio + 1e-9 < rules.balance_threshold
        )
        low_score = score + 1e-9 < activity_t
        no_activity = messages == 0 and works == 0

        if too_many_warns:
            entry.reasons.append(f"варнов {warn_count} > {WARN_LIMIT}")
        elif warn_count > 0:
            entry.reasons.append(f"активных варнов {warn_count}")
        if two_periods:
            entry.reasons.append(
                f"2 периода ниже баланса ({_percent(ratio)} и {_percent(prev_ratio)})"
            )
        elif ratio + 1e-9 < rules.balance_threshold:
            entry.reasons.append(
                f"баланс {_percent(ratio)} < {_percent(rules.balance_threshold)}"
            )
        if low_score:
            entry.reasons.append(
                f"активность 14д {num(score)} < T {num(activity_t)}"
            )
        if no_activity:
            entry.reasons.append("нет сообщений и работ за период")
        if (
            not entry.reasons
            and ratio + 1e-9 >= rules.balance_threshold
            and min(cp_ratio, sp_ratio) < 0.75
        ):
            entry.reasons.append(
                f"один компонент ниже 75% (CP {_percent(cp_ratio)}, SP {_percent(sp_ratio)})"
            )

        if user.immunity_until is not None and user.immunity_until > now:
            paused.append(entry)
        elif is_frozen_now(user, now=now):
            paused.append(entry)
        elif is_admin_id(user.tg_id):
            admins.append(entry)
        elif too_many_warns or two_periods or low_score or no_activity:
            candidates.append(entry)
        elif warn_count > 0 or ratio + 1e-9 < rules.balance_threshold:
            risk.append(entry)
        elif min(cp_ratio, sp_ratio) < 0.75:
            watch.append(entry)
        else:
            ok.append(entry)

    def order(entries: list[ReportEntry]) -> list[ReportEntry]:
        return sorted(entries, key=lambda item: (item.ratio, item.user.id))

    return PeriodReport(
        window=window,
        prev_window=prev_window,
        rules=rules,
        activity_t=activity_t,
        candidates=order(candidates),
        risk=order(risk),
        watch=order(watch),
        ok=order(ok),
        paused=order(paused),
        admins=order(admins),
    )


def _split_into_messages(header: str, lines: list[str]) -> list[str]:
    messages: list[str] = []
    current = header
    for line in lines:
        if len(current) + len(line) + 1 > MAX_MESSAGE_LENGTH:
            messages.append(current)
            current = (
                f"📊 <b>Отчёт по нормам</b> (продолжение)\n{DIVIDER}\n" + line
            )
        else:
            current = f"{current}\n{line}"
    messages.append(current)
    return messages


def format_period_report(report: PeriodReport) -> list[str]:
    rules = report.rules
    header = "\n".join(
        [
            "📊 <b>Отчёт по нормам</b>",
            DIVIDER,
            f"🗓 Период: <b>{report.window.label}</b>",
            (
                f"🎯 Норма: CP {num(rules.cp_norm)} + SP {num(rules.sp_norm)} · "
                f"баланс ≥ {_percent(rules.balance_threshold)}"
            ),
            f"📈 Активность 14д: порог T {num(report.activity_t)}",
            (
                f"🔴 кандидаты {len(report.candidates)} · "
                f"🟠 риск {len(report.risk)} · "
                f"🟡 наблюдение {len(report.watch)} · "
                f"✅ норма {len(report.ok)} · "
                f"⏸ пауза {len(report.paused)}"
            ),
        ]
    )

    if not (report.candidates or report.risk or report.watch or report.ok):
        return [
            header
            + "\n\n🌱 Пока некого проверять: все участники на иммунитете или в заморозке."
        ]

    lines: list[str] = []
    if report.candidates:
        lines += ["", f"🔴 <b>Кандидаты на выбывание</b> ({len(report.candidates)})"]
        lines += [_entry_line(entry, rules) for entry in report.candidates]
    if report.risk:
        lines += ["", f"🟠 <b>Зона риска</b> ({len(report.risk)})"]
        lines += [_entry_line(entry, rules) for entry in report.risk]
    if report.watch:
        lines += ["", f"🟡 <b>Наблюдение</b> ({len(report.watch)})"]
        lines += [_entry_line(entry, rules) for entry in report.watch]

    lines += ["", f"✅ <b>В норме:</b> {len(report.ok)}"]
    if report.paused:
        lines.append(
            f"⏸ <b>На паузе:</b> {len(report.paused)} (иммунитет/заморозка)"
        )
    if report.admins:
        lines += [
            "",
            "👑 <b>Админы</b> (в кандидаты не попадают)",
            *[_entry_line(entry, rules) for entry in report.admins],
        ]

    lines += [
        "",
        hint("Бот только рекомендует: варны, кик и бан применяет админ вручную."),
    ]
    return _split_into_messages(header, lines)


async def build_norm_report(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> list[str]:
    """Формирует одно или несколько сообщений с отчётом."""
    report = await collect_period_report(session, now=now, rules=rules)
    return format_period_report(report)


async def send_norm_report(
    bot: Bot,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> bool:
    """Отправляет отчёт, если сегодня день отчёта. True — если отправили."""
    now = now or utcnow()
    local_today = to_local(now, settings.timezone).date()

    async with async_session_factory() as session:
        rules = rules or await get_rules(session)
        if not await report_due(
            session,
            now=now,
            interval=rules.report_interval_days,
            tz_name=settings.timezone,
        ):
            return False
        if await get_setting(session, LAST_REPORT_KEY) == local_today.isoformat():
            return False

        recipients = tuple(
            dict.fromkeys((*settings.admin_ids, *settings.owner_ids))
        )
        if not recipients:
            logger.warning(
                "Отчёт по нормам: ADMIN_IDS и OWNER_IDS пусты, отправлять некому"
            )
            return False

        report = await collect_period_report(session, now=now, rules=rules)
        chunks = format_period_report(report)

    delivered = 0
    for admin_id in recipients:
        for chunk in chunks:
            try:
                await bot.send_message(admin_id, chunk)
                delivered += 1
            except Exception:
                logger.exception("Не удалось отправить отчёт админу %s", admin_id)

    if delivered == 0:
        logger.error(
            "Отчёт по нормам не доставлен ни одному админу — повтор в следующий цикл"
        )
        return False

    async with async_session_factory() as session:
        if rules.auto_convert:
            try:
                converted = await run_auto_convert(
                    session,
                    window=report.window,
                    rules=rules,
                    now=now,
                )
                if converted:
                    logger.info(
                        "Автоконвертация за %s: операций %s",
                        report.window.label,
                        converted,
                    )
            except Exception:
                logger.exception("Ошибка автоконвертации за %s", report.window.label)
        await set_setting(session, LAST_REPORT_KEY, local_today.isoformat())
        await session.commit()

    return True


_REPORT_WAKE_SECONDS = 60.0


async def norm_report_loop(bot: Bot) -> None:
    """Фоновая задача: следит за расписанием и отправляет отчёт в нужный день.

    Просыпается раз в минуту, поэтому смена времени/интервала через /setreport*
    подхватывается без перезапуска бота.
    """
    last_logged: datetime | None = None
    while True:
        now = utcnow()
        async with async_session_factory() as session:
            rules = await get_rules(session)
        next_run = next_report_run(now, settings.timezone, rules.report_time)
        if last_logged != next_run:
            logger.info(
                "Следующий отчёт по нормам: %s",
                to_local(next_run, settings.timezone).strftime("%d.%m.%Y %H:%M"),
            )
            last_logged = next_run

        delay = max((next_run - now).total_seconds(), 1.0)
        if delay > _REPORT_WAKE_SECONDS:
            await asyncio.sleep(_REPORT_WAKE_SECONDS)
            continue

        await asyncio.sleep(delay)
        try:
            async with async_session_factory() as session:
                fresh_rules = await get_rules(session)
            if await send_norm_report(bot, rules=fresh_rules):
                logger.info("Отчёт по нормам отправлен админам")
        except Exception:
            logger.exception("Ошибка при формировании отчёта по нормам")
