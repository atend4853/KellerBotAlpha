"""Мидлварь, которая выдаёт каждому обраШаркичику свою сессию БД."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from bot.database.base import async_session_factory


class DbSessionMiddleware(BaseMiddleware):
    """Кладёт AsyncSession в data["session"] и закрывает её после обраШаркики."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with async_session_factory() as session:
            data["session"] = session
            return await handler(event, data)
