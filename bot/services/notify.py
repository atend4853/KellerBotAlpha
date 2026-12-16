"""Общая отправка уведомлений участникам и администрации."""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup

from bot.config import settings

logger = logging.getLogger(__name__)


def admin_ids() -> tuple[int, ...]:
    """Уникальные ID админов и владельцев для личных уведомлений."""
    return tuple(dict.fromkeys((*settings.admin_ids, *settings.owner_ids)))


async def send_message(
    bot: Bot | None,
    tg_id: int,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Отправляет личное сообщение; ошибки не прерывают основной сценарий."""
    if bot is None:
        return False
    try:
        await bot.send_message(tg_id, text, reply_markup=markup)
        return True
    except TelegramAPIError as exc:
        logger.warning("Не удалось отправить сообщение %s: %s", tg_id, exc)
        return False
    except Exception:
        logger.exception("Не удалось отправить сообщение %s", tg_id)
        return False


async def send_to_admins(
    bot: Bot | None,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
) -> int:
    """Рассылает уведомление в ЛС каждому админу и владельцу."""
    sent = 0
    for admin_id in admin_ids():
        if await send_message(bot, admin_id, text, markup=markup):
            sent += 1
    return sent
