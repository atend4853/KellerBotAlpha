"""Проверка планового отчёта без ожидания полного периода.

Сдвигает якорь так, чтобы ближайший запуск в REPORT_TIME считался днём отчёта.

Запуск из корня проекта:
    python -m scripts.simulate_report
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from bot.config import settings
from bot.database.base import async_session_factory, init_db
from bot.database.models import utcnow
from bot.services.state import set_setting
from bot.services.timeutils import next_report_run, to_local


async def main() -> None:
    await init_db()
    now = utcnow()
    next_run = next_report_run(now, settings.timezone, settings.report_time)
    next_date = to_local(next_run, settings.timezone).date()
    anchor = next_date - timedelta(days=settings.report_interval_days)

    async with async_session_factory() as session:
        await set_setting(session, "report_anchor_date", anchor.isoformat())
        await set_setting(session, "report_last_date", "")
        await session.commit()

    print(f"Якорь отчёта сдвинут на {anchor}.")
    print(
        "Следующий запуск: "
        f"{to_local(next_run, settings.timezone):%d.%m.%Y %H:%M} ({settings.timezone})."
    )
    print("Оставь бота запущенным — отчёт уйдёт в это время.")


if __name__ == "__main__":
    asyncio.run(main())
