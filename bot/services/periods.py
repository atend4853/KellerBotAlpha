"""Фиксированные периоды отчётов, привязанные к якорной дате.

Окна не скользят за `now`: границы кратны интервалу от даты якоря, которая
хранится в `bot_settings` (`report_anchor_date`). Это нужно, чтобы отчёт,
автоконвертация и проверка «два периода подряд» смотрели на одни и те же
промежутки, даже если бот перезапускался.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.state import get_setting, set_setting
from bot.services.timeutils import local_date_bounds_utc, to_local

ANCHOR_KEY = "report_anchor_date"


@dataclass(frozen=True, slots=True)
class Window:
    """Период [start, end) в naive UTC плюс локальные даты для подписи."""

    start: datetime
    end: datetime
    start_date: date
    end_date: date

    @property
    def label(self) -> str:
        last_day = self.end_date - timedelta(days=1)
        return f"{self.start_date:%d.%m}–{last_day:%d.%m}"


def _window(start_date: date, end_date: date, tz_name: str) -> Window:
    start, end = local_date_bounds_utc(start_date, end_date, tz_name)
    return Window(start=start, end=end, start_date=start_date, end_date=end_date)


def shift_window(window: Window, days: int, tz_name: str) -> Window:
    """Сдвигает окно на целое число дней, сохраняя локальные границы суток."""
    delta = timedelta(days=days)
    return _window(window.start_date + delta, window.end_date + delta, tz_name)


async def get_anchor(session: AsyncSession, today: date) -> date:
    """Возвращает дату якоря; при первом запуске сохраняет сегодняшнюю."""
    raw = await get_setting(session, ANCHOR_KEY)
    if raw:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    await set_setting(session, ANCHOR_KEY, today.isoformat())
    await session.commit()
    return today


async def report_due(
    session: AsyncSession,
    *,
    now: datetime,
    interval: int,
    tz_name: str,
) -> bool:
    """Сегодня день отчёта? Первый отчёт — ровно через интервал после якоря."""
    today = to_local(now, tz_name).date()
    anchor = await get_anchor(session, today)
    elapsed = (today - anchor).days
    return elapsed > 0 and elapsed % interval == 0


async def completed_window(
    session: AsyncSession,
    *,
    now: datetime,
    interval: int,
    tz_name: str,
) -> Window:
    """Последний полностью завершённый период."""
    today = to_local(now, tz_name).date()
    anchor = await get_anchor(session, today)
    elapsed = max(0, (today - anchor).days)
    index = elapsed // interval
    end_date = anchor + timedelta(days=index * interval)
    start_date = end_date - timedelta(days=interval)
    return _window(start_date, end_date, tz_name)


async def current_window(
    session: AsyncSession,
    *,
    now: datetime,
    interval: int,
    tz_name: str,
) -> Window:
    """Текущий период, в котором участники набирают норму."""
    today = to_local(now, tz_name).date()
    anchor = await get_anchor(session, today)
    elapsed = max(0, (today - anchor).days)
    index = elapsed // interval
    start_date = anchor + timedelta(days=index * interval)
    return _window(start_date, start_date + timedelta(days=interval), tz_name)


def previous_window(window: Window, interval: int, tz_name: str) -> Window:
    """Период непосредственно перед указанным."""
    return shift_window(window, -interval, tz_name)
