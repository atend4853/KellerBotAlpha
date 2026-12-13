"""Благодарность /thanks ответом на сообщение."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.services.economy import award_thanks
from bot.services.users import get_or_create_user
from bot.ui import DIVIDER, hint, num

router = Router(name="thanks")


@router.message(Command("thanks"))
async def cmd_thanks(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    replied = message.reply_to_message

    if tg_user is None:
        return
    if replied is None or replied.from_user is None:
        await message.reply(
            "🙏 <b>Нужно сообщение автора</b>\n"
            f"{DIVIDER}\n"
            "Ответь командой /thanks на сообщение, которое тебе понравилось.\n\n"
            + hint("Так автор получит +0.5 CP за полезный вклад.")
        )
        return
    if replied.from_user.is_bot:
        return
    if replied.from_user.id == tg_user.id:
        await message.reply(
            "🙂 <b>Себя благодарить не нужно</b>\n\n"
            + hint("Выбери сообщение другого участника — и Шарки начислит ему CP.")
        )
        return

    giver, _ = await get_or_create_user(session, tg_user)
    receiver, _ = await get_or_create_user(session, replied.from_user)

    awarded = await award_thanks(
        session,
        receiver,
        giver,
        chat_id=message.chat.id,
        message_id=replied.message_id,
    )
    await session.commit()

    if awarded > 0:
        await message.reply(
            f"🙏 <b>+{num(awarded)} CP</b> автору сообщения\n"
            f"{DIVIDER}\n"
            "<i>Спасибо, что замечаете вклад других — именно из этого растёт сообщество.</i>"
        )
    else:
        await message.reply(
            "⏳ <b>Бонус не начислен</b>\n"
            f"{DIVIDER}\n"
            "Лимит благодарностей на сегодня исчерпан "
            "или вы уже благодарили за это сообщение.\n\n"
            + hint("Реакции 🧠/🔥 дают ещё немного CP, но тоже с суточным лимитом.")
        )
