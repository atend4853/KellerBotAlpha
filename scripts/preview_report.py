"""Предпросмотр ручного отчёта по активности без команд Telegram.

Запуск из корня проекта:
    python -m scripts.preview_report
"""

from __future__ import annotations

import asyncio
import sys

from bot.database.base import async_session_factory, init_db
from bot.services.reports import build_activity_report


async def main() -> None:
    # На Windows консоль по умолчанию cp1251 и не печатает эмодзи из отчёта.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    await init_db()
    async with async_session_factory() as session:
        chunks = await build_activity_report(session)
    for chunk in chunks:
        print(chunk)
        print()


if __name__ == "__main__":
    asyncio.run(main())
