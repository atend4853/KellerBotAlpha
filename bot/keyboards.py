"""Inline-клавиатуры и callback helpers."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def _row(*buttons: InlineKeyboardButton) -> list[InlineKeyboardButton]:
    return list(buttons)


def main_menu(*, admin: bool, owner: bool) -> InlineKeyboardMarkup:
    rows = [
        _row(
            InlineKeyboardButton(text="👤 Профиль", callback_data="nav:profile"),
            InlineKeyboardButton(text="📊 Статистика", callback_data="nav:stats"),
        ),
        _row(
            InlineKeyboardButton(text="💱 Обмен", callback_data="nav:exchange"),
        ),
        _row(
            InlineKeyboardButton(text="🧭 Команды", callback_data="nav:help"),
            InlineKeyboardButton(text="📘 Документация", callback_data="nav:docs"),
        ),
    ]
    if admin:
        rows.append(
            _row(
                InlineKeyboardButton(text="👥 Участники", callback_data="nav:users"),
                InlineKeyboardButton(text="🔎 Найти участника", callback_data="nav:status"),
            )
        )
        rows.append(
            _row(
                InlineKeyboardButton(text="⚠️ Варны", callback_data="nav:warnlist"),
                InlineKeyboardButton(text="🚨 Исключения", callback_data="nav:exclusions"),
            )
        )
        rows.append(
            _row(
                InlineKeyboardButton(text="📨 Отчёт", callback_data="nav:report"),
                InlineKeyboardButton(text="⚙️ Правила", callback_data="nav:settings"),
            )
        )
    if owner:
        rows.append(
            _row(
                InlineKeyboardButton(text="💾 Бэкап базы", callback_data="nav:backup"),
            )
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_to_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            _row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")),
        ]
    )


def exchange_menu() -> InlineKeyboardMarkup:
    """Быстрые суммы обмена: 1 SP = 3 CP."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            _row(
                InlineKeyboardButton(text="1 SP → 3 CP", callback_data="ex:do:sp:1"),
                InlineKeyboardButton(text="5 SP → 15 CP", callback_data="ex:do:sp:5"),
            ),
            _row(
                InlineKeyboardButton(text="10 SP → 30 CP", callback_data="ex:do:sp:10"),
                InlineKeyboardButton(text="3 CP → 1 SP", callback_data="ex:do:cp:3"),
            ),
            _row(
                InlineKeyboardButton(text="15 CP → 5 SP", callback_data="ex:do:cp:15"),
                InlineKeyboardButton(text="30 CP → 10 SP", callback_data="ex:do:cp:30"),
            ),
            _row(
                InlineKeyboardButton(text="✏️ Своя сумма", callback_data="ex:custom"),
            ),
            _row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")),
        ]
    )


def docs_menu(*, admin: bool, owner: bool) -> InlineKeyboardMarkup:
    rows = [
        _row(InlineKeyboardButton(text="👥 Для участников", callback_data="docs:users")),
    ]
    if admin:
        rows.append(
            _row(InlineKeyboardButton(text="⚙️ Для админов", callback_data="docs:admins"))
        )
    if owner:
        rows.append(
            _row(InlineKeyboardButton(text="🔐 Для системных админов", callback_data="docs:owners"))
        )
    rows.append(_row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_actions(tg_id: int, *, owner_view: bool) -> InlineKeyboardMarkup:
    rows = [
        _row(
            InlineKeyboardButton(text="⚠️ +1 варн", callback_data=f"usr:warn:{tg_id}"),
            InlineKeyboardButton(text="➖ -1 варн", callback_data=f"usr:unwarn:{tg_id}"),
            InlineKeyboardButton(text="🧹 Снять все", callback_data=f"usr:clearwarns:{tg_id}"),
        ),
        _row(
            InlineKeyboardButton(text="🎁 +5 CP", callback_data=f"usr:grant:cp:{tg_id}:5"),
            InlineKeyboardButton(text="🎁 +1 SP", callback_data=f"usr:grant:sp:{tg_id}:1"),
        ),
        _row(
            InlineKeyboardButton(text="➖ -1 CP", callback_data=f"usr:grant:cp:{tg_id}:-1"),
            InlineKeyboardButton(text="➖ -1 SP", callback_data=f"usr:grant:sp:{tg_id}:-1"),
        ),
        _row(
            InlineKeyboardButton(text="🚫 Kick", callback_data=f"usr:kick:{tg_id}"),
            InlineKeyboardButton(text="🔒 Ban", callback_data=f"usr:ban:{tg_id}"),
        ),
    ]
    if owner_view:
        rows.append(
            _row(
                InlineKeyboardButton(text="❄️ Freeze 7д", callback_data=f"usr:freeze:{tg_id}:7"),
                InlineKeyboardButton(text="☀️ Unfreeze", callback_data=f"usr:unfreeze:{tg_id}"),
            )
        )
        rows.append(
            _row(
                InlineKeyboardButton(
                    text="🛡 Иммунитет 7д", callback_data=f"usr:renewimmunity:{tg_id}:7"
                )
            )
        )
    rows.append(
        _row(
            InlineKeyboardButton(text="🔄 Обновить", callback_data=f"usr:status:{tg_id}"),
            InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu"),
        )
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_action(action: str, tg_id: int, *, label: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            _row(
                InlineKeyboardButton(text=f"✅ {label}", callback_data=f"confirm:{action}:{tg_id}"),
                InlineKeyboardButton(text="Отмена", callback_data=f"usr:status:{tg_id}"),
            )
        ]
    )


def settings_menu(*, owner: bool) -> InlineKeyboardMarkup:
    rows = [
        _row(InlineKeyboardButton(text="🔄 Обновить", callback_data="nav:settings")),
    ]
    if owner:
        rows += [
            _row(
                InlineKeyboardButton(text="🎯 CP норма", callback_data="set:prompt:rule_cp_norm"),
                InlineKeyboardButton(text="🧪 SP норма", callback_data="set:prompt:rule_sp_norm"),
            ),
            _row(
                InlineKeyboardButton(text="🗓 Период", callback_data="set:prompt:rule_norm_days"),
                InlineKeyboardButton(text="⚖️ Баланс", callback_data="set:prompt:rule_balance_threshold"),
            ),
            _row(
                InlineKeyboardButton(text="📈 Активность T", callback_data="set:prompt:rule_activity_t"),
                InlineKeyboardButton(text="💱 Автоконверт", callback_data="set:toggle:rule_auto_convert"),
            ),
            _row(
                InlineKeyboardButton(text="🚦 Строгий", callback_data="set:toggle:rule_strict_norms"),
            ),
            _row(
                InlineKeyboardButton(text="⏱ Кулдаун", callback_data="set:prompt:rule_cooldown_seconds"),
                InlineKeyboardButton(text="✍️ Мин. символов", callback_data="set:prompt:rule_min_message_chars"),
            ),
            _row(
                InlineKeyboardButton(text="📈 Cap text", callback_data="set:prompt:rule_text_daily_cap"),
                InlineKeyboardButton(text="🤝 Cap social", callback_data="set:prompt:rule_social_daily_cap"),
            ),
            _row(
                InlineKeyboardButton(text="🛡 Иммунитет", callback_data="set:prompt:rule_immunity_days"),
                InlineKeyboardButton(text="🗓 Отчёт дн.", callback_data="set:prompt:rule_report_interval_days"),
            ),
            _row(
                InlineKeyboardButton(text="🕛 Время отчёта", callback_data="set:prompt:rule_report_time"),
                InlineKeyboardButton(text="↩️ Сброс", callback_data="set:reset"),
            ),
        ]
    rows.append(_row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[_row(InlineKeyboardButton(text="Отмена", callback_data="nav:menu"))]
    )
