"""Простые key-value настройки Шарки в БД."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import BotSetting


async def get_setting(session: AsyncSession, key: str) -> str | None:
    return await session.scalar(select(BotSetting.value).where(BotSetting.key == key))


async def set_setting(session: AsyncSession, key: str, value: str) -> None:
    setting = await session.get(BotSetting, key)
    if setting is None:
        session.add(BotSetting(key=key, value=value))
    else:
        setting.value = value
