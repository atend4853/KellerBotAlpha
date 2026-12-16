"""Inline-меню и callback-роутинг для кнопочного интерфейса."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id
from bot.database.models import User, WarnRecord, utcnow
from bot.handlers.admin import (
    SETTING_PROMPTS,
    FindState,
    SettingState,
    _group_action_user,
    _notify_exclusion,
    _settings_view,
    build_status_card,
    build_users_page,
    build_warn_appeals_view,
    build_warnlist_view,
    send_db_backup,
)
from bot.handlers.commands import (
    build_docs_text,
    build_help_text,
    build_profile_view,
    build_stats_view,
)
from bot.keyboards import cancel_keyboard, confirm_action, docs_menu, main_menu
from bot.services.grants import grant_points
from bot.services.notify import send_message
from bot.services.reports import build_activity_report
from bot.services.rules import get_rules, reset_rules, update_rule
from bot.services.warns import (
    APPEAL_PENDING,
    add_warn,
    clear_warns,
    decline_warn_appeal,
    revoke_warn,
)
from bot.ui import DIVIDER, hint

router = Router(name="menu")


async def _edit_or_answer(callback: CallbackQuery, text: str, markup=None) -> None:
    msg = callback.message
    if isinstance(msg, Message):
        try:
            await msg.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            await msg.answer(text, reply_markup=markup)
    await callback.answer()


async def _deny(callback: CallbackQuery, text: str = "Недостаточно прав") -> None:
    await callback.answer(text, show_alert=True)


@router.callback_query(F.data == "noop")
async def on_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data == "nav:menu")
async def on_menu(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    tg = callback.from_user
    await state.clear()
    rules = await get_rules(session)
    admin = is_admin_id(tg.id)
    owner = is_owner_id(tg.id)
    text = (
        "🏠 <b>Главное меню</b>\n"
        f"{DIVIDER}\n"
        "Выбери действие кнопками ниже. Команды тоже работают.\n\n"
        + hint(
            f"Норма участия — активность за 14 дней "
            f"(порог T: {rules.activity_t:g} или авто по медиане). "
            "Отчёт по активности — /report у админов."
        )
    )
    await _edit_or_answer(callback, text, main_menu(admin=admin, owner=owner))


@router.callback_query(F.data == "nav:help")
async def on_help(callback: CallbackQuery, session: AsyncSession) -> None:
    tg = callback.from_user
    rules = await get_rules(session)
    admin = is_admin_id(tg.id)
    owner = is_owner_id(tg.id)
    await _edit_or_answer(
        callback,
        build_help_text(rules, admin=admin, owner=owner),
        docs_menu(admin=admin, owner=owner),
    )


@router.callback_query(F.data == "nav:docs")
async def on_docs(callback: CallbackQuery, session: AsyncSession) -> None:
    tg = callback.from_user
    rules = await get_rules(session)
    admin = is_admin_id(tg.id)
    owner = is_owner_id(tg.id)
    await _edit_or_answer(
        callback,
        build_docs_text("users", rules, admin=admin, owner=owner),
        docs_menu(admin=admin, owner=owner),
    )


@router.callback_query(F.data.startswith("docs:"))
async def on_docs_section(callback: CallbackQuery, session: AsyncSession) -> None:
    tg = callback.from_user
    section = (callback.data or "").split(":", 1)[1]
    rules = await get_rules(session)
    admin = is_admin_id(tg.id)
    owner = is_owner_id(tg.id)
    if section == "admins" and not admin:
        await _deny(callback)
        return
    if section == "owners" and not owner:
        await _deny(callback)
        return
    await _edit_or_answer(
        callback,
        build_docs_text(section, rules, admin=admin, owner=owner),
        docs_menu(admin=admin, owner=owner),
    )


@router.callback_query(F.data == "nav:profile")
async def on_profile(callback: CallbackQuery, session: AsyncSession) -> None:
    text, markup = await build_profile_view(session, callback.from_user)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:stats")
async def on_stats(callback: CallbackQuery, session: AsyncSession) -> None:
    text, markup = await build_stats_view(session, callback.from_user)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:users")
async def on_users(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    rules = await get_rules(session)
    text, markup = await build_users_page(session, 0, rules=rules)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:report")
async def on_report(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    chunks = await build_activity_report(session)
    msg = callback.message
    if isinstance(msg, Message):
        for chunk in chunks:
            await msg.answer(chunk)
        await msg.answer("🏠 Меню доступно по кнопке ниже.", reply_markup=main_menu(admin=True, owner=is_owner_id(callback.from_user.id)))
    await callback.answer("Отчёт отправлен")


@router.callback_query(F.data == "nav:backup")
async def on_backup(callback: CallbackQuery) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    msg = callback.message
    if not isinstance(msg, Message):
        await callback.answer("Нет сообщения", show_alert=True)
        return
    await callback.answer("Готовлю копию…")
    ok, detail = await send_db_backup(msg.bot, callback.from_user.id)
    if not ok:
        await msg.answer(
            "⚠️ <b>Бэкап не отправлен</b>\n"
            f"{DIVIDER}\n"
            f"{escape(detail)}",
            reply_markup=main_menu(
                admin=is_admin_id(callback.from_user.id),
                owner=True,
            ),
        )
        return
    await msg.answer(
        "✅ <b>Бэкап отправлен в личные сообщения</b>\n"
        f"{DIVIDER}\n"
        f"📦 <code>{escape(detail)}</code>",
        reply_markup=main_menu(
            admin=is_admin_id(callback.from_user.id),
            owner=True,
        ),
    )


@router.callback_query(F.data == "nav:warnlist")
async def on_warnlist(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    text, markup = await build_warnlist_view(session)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:warnappeals")
async def on_warnappeals(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    text, markup = await build_warn_appeals_view(session)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data.startswith("warn:resolve:"))
async def on_warn_appeal_resolve(
    callback: CallbackQuery, session: AsyncSession
) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Неверный формат", show_alert=True)
        return
    _, _, raw_id, decision = parts
    try:
        record_id = int(raw_id)
    except ValueError:
        await callback.answer("Неверный варн", show_alert=True)
        return

    record = await session.get(WarnRecord, record_id)
    if record is None:
        await callback.answer("Варн не найден", show_alert=True)
        return
    now = utcnow()
    if record.revoked_at is not None or record.expires_at <= now:
        await callback.answer("Варн уже неактивен", show_alert=True)
        return
    if record.appeal_status != APPEAL_PENDING:
        await callback.answer("Апелляция уже рассмотрена", show_alert=True)
        return

    target = await session.get(User, record.user_id)
    actor = await session.scalar(
        select(User).where(User.tg_id == callback.from_user.id)
    )
    if target is None or actor is None:
        await callback.answer("Не найдено", show_alert=True)
        return

    if decision == "accept":
        try:
            result = await revoke_warn(
                session, target=target, actor=actor, warn_id=record.id
            )
        except ValueError as exc:
            await callback.answer(str(exc)[:180], show_alert=True)
            return
        verdict = "✅ Апелляция одобрена: варн снят."
        user_text = (
            "✅ <b>Апелляция на варн одобрена</b>\n"
            f"{DIVIDER}\n"
            f"Варн <code>#{record.id}</code> снят. Спасибо за объяснение."
        )
        answer = f"Варн снят: {result.before}→{result.after}"
    elif decision == "decline":
        await decline_warn_appeal(session, record=record, actor=actor, now=now)
        verdict = "❌ Апелляция отклонена: варн остаётся."
        user_text = (
            "❌ <b>Апелляция на варн отклонена</b>\n"
            f"{DIVIDER}\n"
            f"Варн <code>#{record.id}</code> остаётся в силе."
        )
        answer = "Апелляция отклонена"
    else:
        await callback.answer("Неизвестное решение", show_alert=True)
        return

    await session.commit()

    bot = callback.message.bot if isinstance(callback.message, Message) else None
    await send_message(bot, target.tg_id, user_text)

    text, markup = await build_warn_appeals_view(session)
    msg = callback.message
    if isinstance(msg, Message):
        try:
            await msg.edit_text(verdict + "\n\n" + text, reply_markup=markup)
        except TelegramBadRequest:
            await msg.answer(verdict + "\n\n" + text, reply_markup=markup)
    await callback.answer(answer)


@router.callback_query(F.data == "nav:exclusions")
async def on_exclusions(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    from bot.handlers.admin import build_exclusions_view

    text, markup = await build_exclusions_view(session)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:settings")
async def on_settings(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    text, markup = await _settings_view(session, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data == "nav:status")
async def on_status_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(FindState.user)
    await _edit_or_answer(
        callback,
        "🔎 <b>Поиск участника</b>\n"
        f"{DIVIDER}\n"
        "Отправь @username, числовой ID или <code>id123...</code>.\n\n"
        + hint("Можно просто username без @. Для отмены нажми кнопку ниже."),
        cancel_keyboard(),
    )


@router.message(FindState.user)
async def on_find_user(message: Message, session: AsyncSession, state: FSMContext) -> None:
    tg = message.from_user
    if tg is None or not is_admin_id(tg.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if not raw:
        return
    if raw.lower().startswith("id") and raw[2:].isdigit():
        raw = raw[2:]
    if raw.startswith("@"):
        raw = raw[1:]
    target = None
    if raw.isdigit():
        target = await session.scalar(select(User).where(User.tg_id == int(raw)))
    if target is None:
        target = await session.scalar(
            select(User).where(User.username.is_not(None)).where(
                User.username.ilike(raw)
            )
        )
    if target is None:
        await message.answer(
            "⚠️ <b>Участник не найден</b>\n"
            f"{DIVIDER}\n"
            "Проверь @username/ID или попроси участника написать /start.",
            reply_markup=cancel_keyboard(),
        )
        return
    await state.clear()
    text, markup = await build_status_card(session, target, viewer_id=tg.id)
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("usr:status:"))
async def on_user_status(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    if target is None:
        await callback.answer("Участник не найден", show_alert=True)
        return
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)


@router.callback_query(F.data.startswith("usr:warn:"))
async def on_warn(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    actor = await session.scalar(select(User).where(User.tg_id == callback.from_user.id))
    if target is None or actor is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    result = await add_warn(session, target=target, actor=actor, reason="через кнопку")
    await session.commit()
    if result.crossed and isinstance(callback.message, Message):
        await _notify_exclusion(callback.message.bot, target, result.after)
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer(f"Варны: {result.before}→{result.after}")


@router.callback_query(F.data.startswith("usr:unwarn:"))
async def on_unwarn(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    actor = await session.scalar(select(User).where(User.tg_id == callback.from_user.id))
    if target is None or actor is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    result = await revoke_warn(session, target=target, actor=actor)
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer(f"Варны: {result.before}→{result.after}")


@router.callback_query(F.data.startswith("usr:clearwarns:"))
async def on_clearwarns(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    actor = await session.scalar(select(User).where(User.tg_id == callback.from_user.id))
    if target is None or actor is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    result = await clear_warns(session, target=target, actor=actor)
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer(f"Снято: {result.before}")


@router.callback_query(F.data.startswith("usr:forgive:"))
async def on_forgive(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    from bot.services.lifecycle import forgive_user

    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    if target is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    had = await forgive_user(session, target)
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Предупреждение снято" if had else "Снимать нечего")


@router.callback_query(F.data.startswith("usr:grant:"))
async def on_grant(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    _, _, currency, tg_raw, amount_raw = (callback.data or "").split(":")
    tg_id = int(tg_raw)
    amount = float(amount_raw)
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    actor = await session.scalar(select(User).where(User.tg_id == callback.from_user.id))
    if target is None or actor is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    await grant_points(
        session,
        receiver=target,
        owner=actor,
        currency=currency,
        amount=amount,
        comment="через кнопку",
    )
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Готово")


@router.callback_query(F.data.startswith("usr:kick:") | F.data.startswith("usr:ban:"))
async def on_group_action_confirm(callback: CallbackQuery) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    action, tg_id = (callback.data or "").split(":")[1:]
    label = "Kick" if action == "kick" else "Ban"
    await _edit_or_answer(
        callback,
        f"⚠️ <b>Подтверди действие: {label}</b>\n{DIVIDER}\nID: <code>{escape(tg_id)}</code>",
        confirm_action(action, int(tg_id), label=label),
    )


@router.callback_query(F.data.startswith("confirm:kick:") | F.data.startswith("confirm:ban:"))
async def on_group_action(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_admin_id(callback.from_user.id):
        await _deny(callback)
        return
    _, action, tg_raw = (callback.data or "").split(":")
    tg_id = int(tg_raw)
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    if target is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    ok, err = await _group_action_user(callback.message.bot if isinstance(callback.message, Message) else None, target, permanent=action == "ban")
    if not ok:
        await callback.answer(err[:180], show_alert=True)
        return
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    extra = "🔒 Бан применён." if action == "ban" else "🚫 Кик применён."
    await _edit_or_answer(callback, extra + "\n\n" + text, markup)


@router.callback_query(F.data.startswith("usr:freeze:"))
async def on_freeze(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    from bot.services.lifecycle import freeze_user

    _, _, tg_raw, days_raw = (callback.data or "").split(":")
    target = await session.scalar(select(User).where(User.tg_id == int(tg_raw)))
    if target is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    try:
        await freeze_user(session, target, days=int(days_raw), by_admin=True)
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Заморожен")


@router.callback_query(F.data.startswith("usr:unfreeze:"))
async def on_unfreeze(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    from bot.services.lifecycle import unfreeze_user

    tg_id = int((callback.data or "").rsplit(":", 1)[1])
    target = await session.scalar(select(User).where(User.tg_id == tg_id))
    if target is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    try:
        await unfreeze_user(session, target)
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Разморожен")


@router.callback_query(F.data.startswith("usr:renewimmunity:"))
async def on_renewimmunity(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    _, _, tg_raw, days_raw = (callback.data or "").split(":")
    target = await session.scalar(select(User).where(User.tg_id == int(tg_raw)))
    if target is None:
        await callback.answer("Не найдено", show_alert=True)
        return
    from datetime import timedelta

    target.immunity_until = utcnow() + timedelta(days=int(days_raw))
    await session.commit()
    text, markup = await build_status_card(session, target, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Иммунитет обновлён")


@router.callback_query(F.data.startswith("set:prompt:"))
async def on_set_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    key = (callback.data or "").split(":", 2)[2]
    prompt = SETTING_PROMPTS.get(key)
    if prompt is None:
        await callback.answer("Неизвестная настройка", show_alert=True)
        return
    await state.set_state(SettingState.value)
    await state.update_data(rule_key=key)
    title, example = prompt
    await _edit_or_answer(
        callback,
        f"⚙️ <b>{title}</b>\n{DIVIDER}\n{example}\n\n" + hint("Отправь новое значение одним сообщением."),
        cancel_keyboard(),
    )


@router.message(SettingState.value)
async def on_set_value(message: Message, session: AsyncSession, state: FSMContext) -> None:
    tg = message.from_user
    if tg is None or not is_owner_id(tg.id):
        await state.clear()
        return
    data = await state.get_data()
    key = str(data.get("rule_key") or "")
    raw = (message.text or "").strip()
    prompt = SETTING_PROMPTS.get(key)
    if prompt is None:
        await state.clear()
        return
    try:
        value = await update_rule(session, key, raw)
    except ValueError as exc:
        await message.answer(f"⚠️ <b>Ошибка</b>\n{DIVIDER}\n{escape(str(exc))}", reply_markup=cancel_keyboard())
        return
    await session.commit()
    await state.clear()
    title, _ = prompt
    await message.answer(
        f"✅ <b>{escape(title)}: {escape(str(value))}</b>\n{DIVIDER}\n" + hint("Правило сохранено и уже действует."),
        reply_markup=(await _settings_view(session, viewer_id=tg.id))[1],
    )


@router.callback_query(F.data == "set:reset")
async def on_reset_settings(callback: CallbackQuery, session: AsyncSession) -> None:
    if not is_owner_id(callback.from_user.id):
        await _deny(callback, "Только системный админ")
        return
    await reset_rules(session)
    await session.commit()
    text, markup = await _settings_view(session, viewer_id=callback.from_user.id)
    await _edit_or_answer(callback, text, markup)
    await callback.answer("Сброшено к дефолтам")