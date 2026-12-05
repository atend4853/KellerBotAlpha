"""Соцбонус за полезные реакции 🧠/🔥."""

from __future__ import annotations

from aiogram import Router
from aiogram.enums import ChatType
from aiogram.types import MessageReactionUpdated, ReactionTypeEmoji
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import ChatMessage, User
from bot.services.economy import BONUS_REACTIONS, award_reaction
from bot.services.users import get_or_create_user

router = Router(name="reactions")


@router.message_reaction()
async def on_reaction(event: MessageReactionUpdated, session: AsyncSession) -> None:
    giver_tg = event.user
    if giver_tg is None or giver_tg.is_bot:
        return
    if event.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    added = {
        reaction.emoji
        for reaction in event.new_reaction
        if isinstance(reaction, ReactionTypeEmoji)
    } - {
        reaction.emoji
        for reaction in event.old_reaction
        if isinstance(reaction, ReactionTypeEmoji)
    }
    if not added & BONUS_REACTIONS:
        return

    logged = await session.scalar(
        select(ChatMessage).where(
            ChatMessage.chat_id == event.chat.id,
            ChatMessage.message_id == event.message_id,
        )
    )
    if logged is None:
        return

    receiver = await session.get(User, logged.user_id)
    if receiver is None:
        return

    giver, _ = await get_or_create_user(session, giver_tg)
    await award_reaction(
        session,
        receiver,
        giver,
        chat_id=event.chat.id,
        message_id=event.message_id,
    )
    await session.commit()
