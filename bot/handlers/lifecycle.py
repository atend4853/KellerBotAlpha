"""Команды и кнопки жизненного цикла: апелляция и заморозка."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.keyboards import cancel_keyboard, main_menu
from bot.services.lifecycle import (
    ADAPTATION_DAYS,
    FREEZE_COOLDOWN_DAYS,
    FREEZE_MAX_DAYS,
    FREEZE_MIN_DAYS,
    freeze_user,
    submit_appeal,
)
from bot.services.timeutils import to_local
from bot.services.users import get_or_create_user
from bot.ui import DIVIDER, field, hint, user_label

router = Router(name="lifecycle")


class AppealState(StatesGroup):
    text = State()


def _args(message: Message) -> list[str]:
    return (message.text or "").split()[1:]


def _menu_for(user_id: int):
    return main_menu(admin=is_admin_id(user_id), owner=is_owner_id(user_id))


async def _freeze_reply(
    session: AsyncSession,
    tg_user,
    *,
    days: int,
) -> str:
    user, _ = await get_or_create_user(session, tg_user)
    until = await freeze_user(session, user, days=days)
    await session.commit()
    return "\n".join(
        [
            "❄️ <b>Заморозка оформлена</b>",
            DIVIDER,
            field("👤", "Участник", user_label(user.full_name, user.username)),
            field("📅", "До", f"{to_local(until, settings.timezone):%d.%m.%Y}"),
            field("⏳", "Срок", f"{days} дн."),
            "",
            hint(
                f"После выхода — {ADAPTATION_DAYS} дней адаптации без проверки активности. "
                f"Повторная заморозка доступна через {FREEZE_COOLDOWN_DAYS} дней."
            ),
        ]
    )


async def _appeal_reply(
    message: Message,
    session: AsyncSession,
    *,
    text: str,
) -> str:
    user, _ = await get_or_create_user(session, message.from_user)
    delivered = await submit_appeal(
        session,
        user,
        text,
        getattr(message, "bot", None),
    )
    await session.commit()
    return "\n".join(
        [
            "📝 <b>Апелляция отправлена</b>",
            DIVIDER,
            field("👤", "Участник", user_label(user.full_name, user.username)),
            f"💬 Причина: {text.strip()[:500]}",
            "",
            hint(
                f"Уведомление получили админов: {delivered}. "
                "Пока идёт рассмотрение, Шарки не передаёт вопрос на исключение автоматически."
            ),
        ]
    )


@router.message(Command("appeal"))
async def cmd_appeal(message: Message, session: AsyncSession, state: FSMContext) -> None:
    user, _ = await get_or_create_user(session, message.from_user)
    if user.activity_warning_at is None and user.activity_candidate_at is None:
        await message.answer(
            "📝 <b>Апелляция сейчас не нужна</b>\n"
            f"{DIVIDER}\n"
            "Апелляция доступна, когда есть предупреждение по активности.\n\n"
            + hint("Активность и порог видны в /profile.")
        )
        return
    if user.appeal_requested_at is not None:
        await message.answer(
            "📝 <b>Апелляция уже подана</b>\n"
            f"{DIVIDER}\n"
            "Дождись ответа администрации."
        )
        return

    text = " ".join(_args(message)).strip()
    if not text:
        await state.set_state(AppealState.text)
        await message.answer(
            "📝 <b>Апелляция по активности</b>\n"
            f"{DIVIDER}\n"
            "Коротко опиши уважительную причину, почему активность была низкой.\n\n"
            + hint("Например: болезнь, сессия, командировка. Отправь текстом."),
            reply_markup=cancel_keyboard(),
        )
        return

    await state.clear()
    try:
        reply = await _appeal_reply(message, session, text=text)
    except ValueError as exc:
        await message.answer(f"⚠️ <b>Апелляция не отправлена</b>\n{DIVIDER}\n{exc}")
        return
    await message.answer(reply, reply_markup=_menu_for(message.from_user.id))


@router.message(AppealState.text, F.text, ~F.text.startswith("/"))
async def on_appeal_text(message: Message, session: AsyncSession, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if len(text) < 5:
        await message.answer(
            "⚠️ <b>Слишком коротко</b>\n"
            f"{DIVIDER}\n"
            "Опиши причину хотя бы одним предложением.",
            reply_markup=cancel_keyboard(),
        )
        return
    await state.clear()
    try:
        reply = await _appeal_reply(message, session, text=text)
    except ValueError as exc:
        await message.answer(f"⚠️ <b>Апелляция не отправлена</b>\n{DIVIDER}\n{exc}")
        return
    await message.answer(reply, reply_markup=_menu_for(message.from_user.id))


@router.callback_query(F.data == "life:appeal")
async def on_appeal_button(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    user, _ = await get_or_create_user(session, callback.from_user)
    if user.activity_warning_at is None and user.activity_candidate_at is None:
        await callback.answer(
            "Апелляция доступна только при предупреждении по активности",
            show_alert=True,
        )
        return
    if user.appeal_requested_at is not None:
        await callback.answer("Апелляция уже подана", show_alert=True)
        return

    await state.set_state(AppealState.text)
    msg = callback.message
    text = (
        "📝 <b>Апелляция по активности</b>\n"
        f"{DIVIDER}\n"
        "Коротко опиши уважительную причину, почему активность была низкой.\n\n"
        + hint("Например: болезнь, сессия, командировка. Отправь текстом.")
    )
    if isinstance(msg, Message):
        try:
            await msg.edit_text(text, reply_markup=cancel_keyboard())
        except Exception:
            await msg.answer(text, reply_markup=cancel_keyboard())
    await callback.answer()


@router.message(Command("freeze"))
async def cmd_freeze(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    raw_days = args[0] if args else str(FREEZE_MIN_DAYS)
    try:
        days = int(raw_days)
    except ValueError:
        await message.answer(
            "⚠️ <b>Неверный срок</b>\n"
            f"{DIVIDER}\n"
            f"Заморозка доступна на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней. "
            f"Например: /freeze {FREEZE_MIN_DAYS}"
        )
        return
    try:
        reply = await _freeze_reply(session, message.from_user, days=days)
    except ValueError as exc:
        await message.answer(f"⚠️ <b>Заморозка не оформлена</b>\n{DIVIDER}\n{exc}")
        return
    await message.answer(reply, reply_markup=_menu_for(message.from_user.id))


@router.callback_query(F.data.startswith("life:freeze:"))
async def on_freeze_button(callback: CallbackQuery, session: AsyncSession) -> None:
    raw_days = (callback.data or "").rsplit(":", 1)[1]
    try:
        days = int(raw_days)
        reply = await _freeze_reply(session, callback.from_user, days=days)
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    except Exception:
        await callback.answer("Не удалось оформить заморозку", show_alert=True)
        return

    msg = callback.message
    if isinstance(msg, Message):
        try:
            await msg.edit_text(reply, reply_markup=_menu_for(callback.from_user.id))
        except Exception:
            await msg.answer(reply, reply_markup=_menu_for(callback.from_user.id))
    await callback.answer("Заморозка оформлена")
