"""Команды и кнопки жизненного цикла: апелляции и заморозка."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.database.models import WarnRecord, utcnow
from bot.keyboards import cancel_keyboard, main_menu, warn_choice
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
from bot.services.warns import (
    APPEAL_PENDING,
    active_warn_records,
    submit_warn_appeal,
)
from bot.ui import DIVIDER, field, hint, user_label

router = Router(name="lifecycle")


class AppealState(StatesGroup):
    text = State()


class WarnAppealState(StatesGroup):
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


def _warn_choice_text(records: list[WarnRecord], *, include_activity: bool) -> str:
    lines = [
        "📝 <b>Апелляция</b>",
        DIVIDER,
        "Выбери, на что подать апелляцию:",
        "",
    ]
    for record in records:
        reason = escape((record.reason or "причина не указана").strip())
        lines.append(
            f"⚠️ <b>#{record.id}</b> · {reason} · до "
            f"{to_local(record.expires_at, settings.timezone):%d.%m.%Y}"
        )
    if include_activity:
        lines += [
            "",
            "📉 Есть предупреждение по активности — можно подать отдельную апелляцию.",
        ]
    lines += [
        "",
        hint("Одна апелляция на варн. Решение принимает человек-админ."),
    ]
    return "\n".join(lines)


def _warn_choice_keyboard(records: list[WarnRecord], *, include_activity: bool):
    items = [
        (record.id, " ".join((record.reason or "без причины").split()))
        for record in records
    ]
    return warn_choice(items, include_activity=include_activity)


def _warn_appeal_prompt(record: WarnRecord) -> str:
    reason = escape((record.reason or "не указана").strip())
    return "\n".join(
        [
            f"📝 <b>Апелляция на варн #{record.id}</b>",
            DIVIDER,
            f"⚠️ Причина варна: {reason}",
            f"📅 Действует до {to_local(record.expires_at, settings.timezone):%d.%m.%Y}",
            "",
            "Опиши, почему варн стоит снять. Отправь текстом.",
            hint("Одна апелляция на варн. Решение принимает человек-админ."),
        ]
    )


async def _prompt_warn_appeal(
    message: Message,
    state: FSMContext,
    record: WarnRecord,
) -> None:
    await state.set_state(WarnAppealState.text)
    await state.update_data(warn_id=record.id)
    await message.answer(_warn_appeal_prompt(record), reply_markup=cancel_keyboard())


async def _edit_or_answer(callback: CallbackQuery, text: str, markup) -> None:
    msg = callback.message
    if isinstance(msg, Message):
        try:
            await msg.edit_text(text, reply_markup=markup)
        except TelegramAPIError:
            await msg.answer(text, reply_markup=markup)
    await callback.answer()


async def _warn_appeal_reply(
    message: Message,
    session: AsyncSession,
    *,
    warn_id: int,
    text: str,
) -> str:
    user, _ = await get_or_create_user(session, message.from_user)
    record, delivered = await submit_warn_appeal(
        session,
        target=user,
        warn_id=warn_id,
        text=text,
        bot=getattr(message, "bot", None),
    )
    await session.commit()
    return "\n".join(
        [
            "📝 <b>Апелляция на варн отправлена</b>",
            DIVIDER,
            field("👤", "Участник", user_label(user.full_name, user.username)),
            field("⚠️", "Варн", f"#{record.id}"),
            f"💬 Причина: {escape((record.appeal_text or text).strip()[:500])}",
            "",
            hint(
                f"Уведомление получили админов: {delivered}. "
                "Решение о снятии варна принимает человек-админ."
            ),
        ]
    )


async def _begin_activity_appeal(
    message: Message,
    session: AsyncSession,
    state: FSMContext,
    user,
    *,
    text: str,
) -> None:
    if user.activity_warning_at is None and user.activity_candidate_at is None:
        await message.answer(
            "📝 <b>Апелляция по активности не нужна</b>\n"
            f"{DIVIDER}\n"
            "Предупреждения по активности сейчас нет.\n\n"
            + hint("Если есть активный варн, выбери его в /appeal.")
        )
        return
    if user.appeal_requested_at is not None:
        await message.answer(
            "📝 <b>Апелляция по активности уже подана</b>\n"
            f"{DIVIDER}\n"
            "Дождись ответа администрации."
        )
        return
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


@router.message(Command("appeal"))
async def cmd_appeal(message: Message, session: AsyncSession, state: FSMContext) -> None:
    user, _ = await get_or_create_user(session, message.from_user)
    args = _args(message)
    records = await active_warn_records(session, user, now=utcnow())
    open_records = [item for item in records if item.appeal_requested_at is None]
    has_activity = (
        user.activity_warning_at is not None or user.activity_candidate_at is not None
    )

    if args and args[0].lower() in {"activity", "активность"}:
        await _begin_activity_appeal(
            message, session, state, user, text=" ".join(args[1:]).strip()
        )
        return

    if args and args[0].lstrip("#").isdigit():
        warn_id = int(args[0].lstrip("#"))
        text = " ".join(args[1:]).strip()
        record = next((item for item in records if item.id == warn_id), None)
        if record is None:
            await message.answer(
                "⚠️ <b>Варн не найден</b>\n"
                f"{DIVIDER}\n"
                "Он уже снят, истёк или принадлежит другому участнику.\n\n"
                + hint("Список активных варнов — в /appeal без аргументов.")
            )
            return
        if record.appeal_status == APPEAL_PENDING:
            await message.answer(
                "📝 <b>Апелляция уже подана</b>\n"
                f"{DIVIDER}\n"
                f"На варн #{record.id} уже есть апелляция. Дождись решения админа."
            )
            return
        if record.appeal_requested_at is not None:
            await message.answer(
                "📝 <b>Апелляция уже рассмотрена</b>\n"
                f"{DIVIDER}\n"
                f"По варну #{record.id} решение уже принято."
            )
            return
        if not text:
            await _prompt_warn_appeal(message, state, record)
            return
        try:
            reply = await _warn_appeal_reply(message, session, warn_id=warn_id, text=text)
        except ValueError as exc:
            await message.answer(f"⚠️ <b>Апелляция не отправлена</b>\n{DIVIDER}\n{exc}")
            return
        await message.answer(reply, reply_markup=_menu_for(message.from_user.id))
        return

    if has_activity and open_records and not args:
        await message.answer(
            _warn_choice_text(open_records, include_activity=True),
            reply_markup=_warn_choice_keyboard(open_records, include_activity=True),
        )
        return

    if has_activity:
        await _begin_activity_appeal(
            message, session, state, user, text=" ".join(args).strip()
        )
        return

    if open_records:
        await message.answer(
            _warn_choice_text(open_records, include_activity=False),
            reply_markup=_warn_choice_keyboard(open_records, include_activity=False),
        )
        return

    if records:
        await message.answer(
            "📝 <b>Апелляции уже поданы</b>\n"
            f"{DIVIDER}\n"
            "По всем активным варнам апелляция уже подана или рассмотрена.\n\n"
            + hint("Новый варн можно будет обжаловать через /appeal.")
        )
        return

    await message.answer(
        "📝 <b>Апелляция сейчас не нужна</b>\n"
        f"{DIVIDER}\n"
        "Нет ни предупреждения по активности, ни активных варнов.\n\n"
        + hint("Активность и порог видны в /profile.")
    )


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


@router.message(WarnAppealState.text, F.text, ~F.text.startswith("/"))
async def on_warn_appeal_text(
    message: Message, session: AsyncSession, state: FSMContext
) -> None:
    data = await state.get_data()
    warn_id = int(data.get("warn_id") or 0)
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
        reply = await _warn_appeal_reply(
            message, session, warn_id=warn_id, text=text
        )
    except ValueError as exc:
        await message.answer(f"⚠️ <b>Апелляция не отправлена</b>\n{DIVIDER}\n{exc}")
        return
    await message.answer(reply, reply_markup=_menu_for(message.from_user.id))


@router.callback_query(F.data == "life:appeal")
async def on_appeal_button(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext
) -> None:
    user, _ = await get_or_create_user(session, callback.from_user)
    records = await active_warn_records(session, user, now=utcnow())
    open_records = [item for item in records if item.appeal_requested_at is None]
    has_activity = (
        user.activity_warning_at is not None or user.activity_candidate_at is not None
    )

    if open_records:
        await _edit_or_answer(
            callback,
            _warn_choice_text(open_records, include_activity=has_activity),
            _warn_choice_keyboard(open_records, include_activity=has_activity),
        )
        return
    if records:
        await callback.answer(
            "По всем активным варнам апелляция уже подана или рассмотрена",
            show_alert=True,
        )
        return
    if not has_activity:
        await callback.answer(
            "Апелляция доступна только при предупреждении по активности "
            "или активном варне",
            show_alert=True,
        )
        return
    if user.appeal_requested_at is not None:
        await callback.answer("Апелляция уже подана", show_alert=True)
        return

    await state.set_state(AppealState.text)
    text = (
        "📝 <b>Апелляция по активности</b>\n"
        f"{DIVIDER}\n"
        "Коротко опиши уважительную причину, почему активность была низкой.\n\n"
        + hint("Например: болезнь, сессия, командировка. Отправь текстом.")
    )
    await _edit_or_answer(callback, text, cancel_keyboard())


@router.callback_query(F.data.startswith("warn:appeal:"))
async def on_warn_appeal_button(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext
) -> None:
    user, _ = await get_or_create_user(session, callback.from_user)
    try:
        warn_id = int((callback.data or "").rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Неверный варн", show_alert=True)
        return
    records = await active_warn_records(session, user, now=utcnow())
    record = next((item for item in records if item.id == warn_id), None)
    if record is None:
        await callback.answer("Варн уже неактивен", show_alert=True)
        return
    if record.appeal_status == APPEAL_PENDING:
        await callback.answer("Апелляция на этот варн уже подана", show_alert=True)
        return
    if record.appeal_requested_at is not None:
        await callback.answer("Апелляция на этот варн уже рассмотрена", show_alert=True)
        return

    await state.set_state(WarnAppealState.text)
    await state.update_data(warn_id=record.id)
    await _edit_or_answer(callback, _warn_appeal_prompt(record), cancel_keyboard())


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
