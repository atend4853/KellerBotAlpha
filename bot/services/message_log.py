"""Журнал сообщений: нужен, чтобы находить автора по реакции."""

from __future__ import annotations

from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import ChatMessage, User


async def log_message(session: AsyncSession, message: Message, user: User) -> None:
    if message.message_id is None:
        return

    exists = await session.scalar(
        select(ChatMessage.id).where(
            ChatMessage.chat_id == message.chat.id,
            ChatMessage.message_id == message.message_id,
        )
    )
    if exists is not None:
        return

    session.add(
        ChatMessage(
            chat_id=message.chat.id,
            message_id=message.message_id,
            user_id=user.id,
        )
    )
