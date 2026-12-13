"""SP за раШарки: админ публикует файл с подписью в научной теме."""

from __future__ import annotations

import logging
from html import escape

from aiogram import Router
from aiogram.filters import BaseFilter
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, settings
from bot.services.science import (
    KIND_REPLY_LABELS,
    award_work_sp,
    find_author,
    parse_caption,
)
from bot.services.users import get_or_create_user
from bot.ui import DIVIDER, field, hint, num, user_label

logger = logging.getLogger(__name__)

router = Router(name="sp")


def _has_file(message: Message) -> bool:
    """К сообщению прикреплён файл (документ, фото, видео и т.п.)."""
    return any(
        value is not None
        for value in (
            message.document,
            message.photo,
            message.video,
            message.audio,
            message.animation,
            message.voice,
            message.video_note,
        )
    )


def _in_science_place(message: Message) -> bool:
    """Сообщение в научной теме супергруппы или в отдельном научном чате."""
    science_chat_id = settings.science_chat_id
    if science_chat_id is None:
        return False
    if message.chat.id == science_chat_id:
        return True
    # Тема (forum topic) внутри супергруппы: message_thread_id = ID темы.
    return (
        settings.group_id is not None
        and message.chat.id == settings.group_id
        and message.message_thread_id == science_chat_id
    )


class ScienceWorkFilter(BaseFilter):
    """Файл от админа в научной теме; подпись проверяет обраШаркичик."""

    async def __call__(self, message: Message) -> bool:
        user = message.from_user
        if user is None or not is_admin_id(user.id):
            return False
        return _in_science_place(message) and _has_file(message)


@router.message(ScienceWorkFilter())
async def on_science_work(
    message: Message,
    session: AsyncSession,
) -> None:
    """Начисляет SP автору, указанному в подписи файла."""
    admin_tg = message.from_user
    if admin_tg is None:
        return

    caption = (message.caption or "").strip()
    # Файлы без подписи и обычные комментарии не считаем ошибкой оформления.
    if not caption:
        return

    mark = parse_caption(caption)
    if mark is None:
        low = caption.lower()
        markers = ("автор", "article", "стат", "отрыв", "отрез", "sp", "сп")
        if not any(marker in low for marker in markers):
            return
        await message.reply(
            "⚠️ <b>Не разобрал подпись</b>\n"
            f"{DIVIDER}\n"
            "Нужно: <code>Автор: @username - статья/отрывок - 5 SP</code>\n\n"
            + hint("Тип — «статья» или «отрывок» (можно «отрезок»). Сумму указываешь сам.")
        )
        return

    author = await find_author(session, mark.author_ref)
    if author is None:
        await message.reply(
            f"🔎 <b>Не нашёл автора</b> <code>{escape(mark.author_ref)}</code>\n"
            f"{DIVIDER}\n"
            "Пусть он напишет Шарки /start, после чего повтори публикацию.\n\n"
            + hint("Если у автора нет username, укажи id и его Telegram ID.")
        )
        return

    admin, _ = await get_or_create_user(session, admin_tg)
    operation = await award_work_sp(
        session,
        author=author,
        admin=admin,
        mark=mark,
        chat_id=message.chat.id,
        message_id=message.message_id,
    )
    if operation is None:
        await message.reply(
            "⏸ <b>За эту раШарки SP уже начислены.</b>\n\n"
            + hint("Можно опубликовать другую раШарки — она будет учтена.")
        )
        return

    await session.commit()

    await message.reply(
        f"✅ <b>{user_label(author.full_name, author.username)}</b> "
        f"получил <b>+{num(mark.amount)} SP</b> за {KIND_REPLY_LABELS[mark.kind]}.\n"
        f"{DIVIDER}\n"
        + field("🧪", "Всего SP", num(author.sp_balance))
        + "\n"
        + field(
            "📝",
            "РаШарки",
            f"статей {author.articles_count}, отрывков {author.excerpts_count}",
        )
        + "\n\n"
        + hint("Повтор этой публикации SP не начислит.")
    )
