"""Точка входа: настройка логирования, БД, отчёты и запуск polling."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeChat

from bot.config import settings
from bot.database.base import close_db, init_db
from bot.handlers import (
    admin_router,
    commands_router,
    exchange_router,
    menu_router,
    messages_router,
    reactions_router,
    sp_router,
    start_router,
    thanks_router,
)
from bot.middlewares import DbSessionMiddleware
from bot.services.reports import norm_report_loop

BOT_COMMANDS = [
    BotCommand(command="start", description="✨ Меню и регистрация"),
    BotCommand(command="profile", description="👤 Профиль: SP, CP, статусы"),
    BotCommand(command="stats", description="📊 Статистика и прогресс норм"),
    BotCommand(command="exchange", description="💱 Обмен SP ↔ CP"),
    BotCommand(command="thanks", description="🙏 Поблагодарить автора (реплай)"),
    BotCommand(command="docs", description="📘 Документация по ролям"),
    BotCommand(command="help", description="🧭 Мини-гайд"),
]

ADMIN_BOT_COMMANDS = [
    *BOT_COMMANDS,
    BotCommand(command="report", description="📨 Отчёт по нормам сейчас"),
    BotCommand(command="users", description="👥 Список участников"),
    BotCommand(command="status", description="🔎 Статус/поиск участника"),
    BotCommand(command="settings", description="⚙️ Правила (просмотр)"),
    BotCommand(command="grant", description="🎁 Начислить/списать CP/SP"),
    BotCommand(command="audit", description="📜 Журнал операций"),
    BotCommand(command="warnlist", description="⚠️ Список варнов"),
    BotCommand(command="exclusions", description="🚨 Кандидаты на исключение"),
    BotCommand(command="warn", description="⚠️ Выдать варн"),
    BotCommand(command="unwarn", description="➖ Снять варн"),
    BotCommand(command="setwarns", description="🎚 Точное число варнов"),
    BotCommand(command="clearwarns", description="🧹 Снять все варны"),
    BotCommand(command="kick", description="🚫 Удалить из группы"),
    BotCommand(command="ban", description="🔒 Запретить возврат"),
    BotCommand(command="adduser", description="➕ Добавить участника в БД"),
    BotCommand(command="deluser", description="🗑 Удалить участника из БД"),
]

OWNER_BOT_COMMANDS = [
    *ADMIN_BOT_COMMANDS,
    BotCommand(command="backup", description="💾 Резервная копия базы"),
    BotCommand(command="setnorm", description="🎯 Норма CP/SP"),
    BotCommand(command="setperiod", description="🗓 Период нормы"),
    BotCommand(command="setbalance", description="⚖️ Порог баланса CP/SP"),
    BotCommand(command="setactivity", description="📈 Порог активности 14д"),
    BotCommand(command="setautoconvert", description="💱 Автоконвертация излишков"),
    BotCommand(command="setstrict", description="🚦 Строгий контроль"),
    BotCommand(command="setimmunity", description="🛡 Срок защиты новичка"),
    BotCommand(command="renewimmunity", description="♻️ Продлить защиту участнику"),
    BotCommand(command="setcooldown", description="⏱ Кулдаун сообщений"),
    BotCommand(command="setminchars", description="✍️ Минимум символов"),
    BotCommand(command="setcap", description="📈 Дневные потолки CP"),
    BotCommand(command="setpair", description="🤝 Лимиты реакций и /thanks"),
    BotCommand(command="setreport", description="🗓 Интервал отчётов"),
    BotCommand(command="setreporttime", description="🕛 Время отчёта"),
    BotCommand(command="resetsettings", description="↩️ Сбросить правила"),
    BotCommand(command="freeze", description="❄️ Заморозка участника"),
    BotCommand(command="unfreeze", description="☀️ Снять заморозку"),
]


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stdout,
    )
    # События aiogram слишком шумные на уровне INFO
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def setup_bot_commands(bot: Bot) -> None:
    """Обновляет меню команд: общее, админское и отдельное для владельцев."""
    logger = logging.getLogger(__name__)

    await bot.set_my_commands(BOT_COMMANDS)

    admins = tuple(dict.fromkeys((*settings.admin_ids, *settings.owner_ids)))
    for admin_id in admins:
        try:
            await bot.set_my_commands(
                ADMIN_BOT_COMMANDS,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception:
            logger.warning(
                "Не удалось обновить админ-меню для %s: возможно, чат с ботом ещё не открыт",
                admin_id,
            )

    for owner_id in settings.owner_ids:
        try:
            await bot.set_my_commands(
                OWNER_BOT_COMMANDS,
                scope=BotCommandScopeChat(chat_id=owner_id),
            )
        except Exception:
            logger.warning(
                "Не удалось обновить меню владельца для %s: чат с ботом ещё не открыт",
                owner_id,
            )


async def main() -> None:
    setup_logging()
    logger = logging.getLogger(__name__)

    await init_db()
    logger.info("База данных готова: %s", settings.db_url)
    if not settings.admin_ids:
        logger.warning("ADMIN_IDS пуст — админ-команды и отчёты недоступны")

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()

    db_middleware = DbSessionMiddleware()
    dp.message.middleware(db_middleware)
    dp.callback_query.middleware(db_middleware)
    dp.message_reaction.middleware(db_middleware)

    dp.include_router(start_router)
    dp.include_router(commands_router)
    dp.include_router(admin_router)
    dp.include_router(sp_router)
    dp.include_router(thanks_router)
    dp.include_router(reactions_router)
    dp.include_router(exchange_router)
    dp.include_router(menu_router)
    dp.include_router(messages_router)

    report_task = asyncio.create_task(norm_report_loop(bot), name="norm-report")

    try:
        await setup_bot_commands(bot)
        logger.info("Меню команд обновлено")

        logger.info("Бот запущен, слушаю Telegram...")
        await dp.start_polling(bot)
    finally:
        report_task.cancel()
        with suppress(asyncio.CancelledError):
            await report_task
        await bot.session.close()
        await close_db()
        logger.info("Бот остановлен, соединения закрыты")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
