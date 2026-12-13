"""ОбраШаркика сообщений в группах: журнал и CP за текст."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.economy import award_message_cp
from bot.services.message_log import log_message
from bot.services.users import get_or_create_user

router = Router(name="messages")

GROUP_TYPES = [ChatType.GROUP, ChatType.SUPERGROUP]


@router.message(F.chat.type.in_(GROUP_TYPES))
async def on_group_message(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None or tg_user.is_bot:
        return

    user, _ = await get_or_create_user(session, tg_user)
    await log_message(session, message, user)

    # Команды не оплачиваем, но в журнал сообщений они попадают.
    if message.text and not message.text.startswith("/"):
        await award_message_cp(session, user, message.text)

    await session.commit()
