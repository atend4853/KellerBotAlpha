"""Работа с часовым поясом сообщества и суточными окнами."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def local_date_bounds_utc(
    start_date: date,
    end_date: date,
    tz_name: str,
) -> tuple[datetime, datetime]:
    """Границы [start_date, end_date) в локальных сутках, результат — naive UTC."""
    tz = ZoneInfo(tz_name)
    start = datetime.combine(start_date, time.min, tzinfo=tz)
    end = datetime.combine(end_date, time.min, tzinfo=tz)
    return (
        start.astimezone(UTC).replace(tzinfo=None),
        end.astimezone(UTC).replace(tzinfo=None),
    )


def local_day_bounds_utc(now_utc: datetime, tz_name: str) -> tuple[datetime, datetime]:
    """Границы текущих суток в часовом поясе сообщества, переведённые в naive UTC."""
    tz = ZoneInfo(tz_name)
    local_now = now_utc.replace(tzinfo=UTC).astimezone(tz)
    local_start = datetime.combine(local_now.date(), time.min, tzinfo=tz)
    local_end = local_start + timedelta(days=1)
    return (
        local_start.astimezone(UTC).replace(tzinfo=None),
        local_end.astimezone(UTC).replace(tzinfo=None),
    )


def to_local(now_utc: datetime, tz_name: str) -> datetime:
    """Переводит naive UTC в локальное время сообщества для отображения."""
    return now_utc.replace(tzinfo=UTC).astimezone(ZoneInfo(tz_name))


def next_report_run(now_utc: datetime, tz_name: str, at_time: time) -> datetime:
    """Ближайший запуск отчёта в локальное время, результат — naive UTC."""
    tz = ZoneInfo(tz_name)
    local_now = now_utc.replace(tzinfo=UTC).astimezone(tz)
    candidate = datetime.combine(local_now.date(), at_time, tzinfo=tz)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC).replace(tzinfo=None)
