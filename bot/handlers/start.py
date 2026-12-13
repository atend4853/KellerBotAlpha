"""Команда /start: регистрация участника и краткий профиль."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.database.models import utcnow
from bot.keyboards import main_menu
from bot.services.rules import get_rules
from bot.services.timeutils import to_local
from bot.services.users import get_or_create_user
from bot.ui import DIVIDER, field, hint, num, user_label

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return

    user, created = await get_or_create_user(session, tg_user)
    rules = await get_rules(session)
    await session.commit()

    headline = "Добро пожаловать в сообщество" if created else "Рады видеть тебя снова"
    icon = "✨" if created else "🌿"

    lines = [
        f"{icon} <b>{headline}, {user_label(user.full_name, user.username)}!</b>",
        DIVIDER,
        field(
            "🧪",
            "SP",
            f"{num(user.sp_balance)} на кошельке · {num(user.sp_earned)} зараШаркино",
        ),
        field(
            "💬",
            "CP",
            f"{num(user.cp_balance)} на кошельке · {num(user.cp_earned)} зараШаркино",
        ),
        field("📈", "Активность за 14 дней", num(user.active_score_14d)),
    ]

    if user.immunity_until and user.immunity_until > utcnow():
        lines.append(
            field(
                "🛡",
                "Иммунитет новичка",
                f"до {to_local(user.immunity_until, settings.timezone):%d.%m.%Y}",
            )
        )

    lines += [
        "",
        "<b>Куда дальше</b>",
        "• 👤 /profile — твои баллы и статусы",
        "• 📊 /stats — прогресс за сегодня и нормы",
        "• 🧭 /help — все команды",
        "",
        hint(
            f"Активность за 14 дней пока справочная — на баллы не влияет. "
            f"Защита новичка: {rules.immunity_days} дн."
        ),
    ]

    await message.answer(
        "\n".join(lines),
        reply_markup=main_menu(admin=is_admin_id(tg_user.id), owner=is_owner_id(tg_user.id)),
    )
