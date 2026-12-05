"""Обмен валют: /exchange, кнопка в меню и быстрые суммы."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards import cancel_keyboard, exchange_menu
from bot.services.exchange import exchange, parse_exchange_amount
from bot.services.rules import Rules, get_rules
from bot.services.users import get_or_create_user
from bot.ui import DIVIDER, field, hint, num

router = Router(name="exchange")


class ExchangeState(StatesGroup):
    amount = State()


def _menu_text(user, rules: Rules) -> str:
    return "\n".join(
        [
            "💱 <b>Обмен валют</b>",
            DIVIDER,
            "Курс: <b>1 SP = 3 CP</b>",
            field("🧪", "SP на кошельке", num(user.sp_balance)),
            field("💬", "CP на кошельке", num(user.cp_balance)),
            "",
            hint("Обмен меняет только кошелёк: «заработано» и нормы не трогаются."),
            hint("/exchange sp 3 — отдать 3 SP · /exchange cp 9 — отдать 9 CP (кратно 3)."),
        ]
    )


async def _respond(
    target: Message | CallbackQuery,
    text: str,
    markup=None,
) -> None:
    if isinstance(target, CallbackQuery):
        msg = target.message
        if isinstance(msg, Message):
            try:
                await msg.edit_text(text, reply_markup=markup)
            except TelegramBadRequest:
                await msg.answer(text, reply_markup=markup)
        await target.answer()
        return
    await target.answer(text, reply_markup=markup)


async def _menu(
    target: Message | CallbackQuery,
    session: AsyncSession,
    tg_user,
) -> None:
    user, _ = await get_or_create_user(session, tg_user)
    rules = await get_rules(session)
    await session.commit()
    await _respond(target, _menu_text(user, rules), exchange_menu())


async def _perform(
    target: Message | CallbackQuery,
    session: AsyncSession,
    tg_user,
    give: str,
    amount_raw: str,
) -> None:
    user, _ = await get_or_create_user(session, tg_user)
    rules = await get_rules(session)
    try:
        amount = parse_exchange_amount(str(amount_raw))
        result = await exchange(session, user=user, give=give, amount=amount)
    except ValueError as exc:
        text = (
            "⚠️ <b>Обмен не выполнен</b>\n"
            f"{DIVIDER}\n"
            f"{escape(str(exc))}\n\n"
            + _menu_text(user, rules)
        )
        await _respond(target, text, exchange_menu())
        return

    await session.commit()
    received_label = "CP" if result.give == "sp" else "SP"
    text = "\n".join(
        [
            "✅ <b>Обмен выполнен</b>",
            DIVIDER,
            (
                f"🔁 {result.amount} {result.give.upper()} → "
                f"<b>{num(result.received)} {received_label}</b>"
            ),
            field("🧪", "SP на кошельке", num(result.sp_balance)),
            field("💬", "CP на кошельке", num(result.cp_balance)),
            "",
            hint("«Заработано» и нормы не изменились: обмен идёт только по кошельку."),
        ]
    )
    await _respond(target, text, exchange_menu())


@router.message(Command("exchange"))
async def cmd_exchange(
    message: Message,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    args = (message.text or "").split()[1:]
    if not args:
        await state.clear()
        await _menu(message, session, tg_user)
        return
    if len(args) != 2 or args[0].lower() not in {"sp", "cp"}:
        await message.answer(
            "⚠️ <b>Формат обмена</b>\n"
            f"{DIVIDER}\n"
            "/exchange sp 3 — отдать 3 SP и получить 9 CP\n"
            "/exchange cp 9 — отдать 9 CP и получить 3 SP (кратно 3)",
            reply_markup=exchange_menu(),
        )
        return
    await state.clear()
    await _perform(message, session, tg_user, args[0].lower(), args[1])


@router.callback_query(F.data == "nav:exchange")
async def on_exchange_menu(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    await state.clear()
    await _menu(callback, session, callback.from_user)


@router.callback_query(F.data.startswith("ex:do:"))
async def on_exchange_do(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Неизвестная операция", show_alert=True)
        return
    _, _, give, amount = parts
    if give not in {"sp", "cp"}:
        await callback.answer("Неизвестная валюта", show_alert=True)
        return
    await _perform(callback, session, callback.from_user, give, amount)


@router.callback_query(F.data == "ex:custom")
async def on_exchange_custom(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await state.set_state(ExchangeState.amount)
    await _respond(
        callback,
        "✏️ <b>Своя сумма</b>\n"
        f"{DIVIDER}\n"
        "Отправь одним сообщением:\n"
        "<code>sp 7</code> — отдать 7 SP\n"
        "<code>cp 12</code> — отдать 12 CP (кратно 3)\n\n"
        + hint("Курс: 1 SP = 3 CP. Обмен идёт только по кошельку."),
        cancel_keyboard(),
    )


@router.message(ExchangeState.amount)
async def on_exchange_amount(
    message: Message,
    session: AsyncSession,
    state: FSMContext,
) -> None:
    tg_user = message.from_user
    if tg_user is None:
        await state.clear()
        return
    parts = (message.text or "").strip().lower().split()
    if len(parts) != 2 or parts[0] not in {"sp", "cp"}:
        await message.answer(
            "⚠️ <b>Не разобрал сумму</b>\n"
            f"{DIVIDER}\n"
            "Нужно: <code>sp 7</code> или <code>cp 12</code>.",
            reply_markup=cancel_keyboard(),
        )
        return
    await state.clear()
    await _perform(message, session, tg_user, parts[0], parts[1])
