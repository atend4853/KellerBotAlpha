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
            InlineKeyboardButton(text="❄️ Заморозка 7д", callback_data="life:freeze:7"),
            InlineKeyboardButton(text="📝 Апелляция", callback_data="life:appeal"),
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


def warn_appeal_actions(record_id: int) -> InlineKeyboardMarkup:
    """Кнопки решения по апелляции на варн для админа."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            _row(
                InlineKeyboardButton(
                    text="✅ Снять варн",
                    callback_data=f"warn:resolve:{record_id}:accept",
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"warn:resolve:{record_id}:decline",
                ),
            )
        ]
    )


def warn_choice(
    items: list[tuple[int, str]],
    *,
    include_activity: bool = False,
) -> InlineKeyboardMarkup:
    """Список активных варнов участника для подачи апелляции."""
    rows = [
        [
            InlineKeyboardButton(
                text=f"⚠️ #{warn_id} · {label[:32]}",
                callback_data=f"warn:appeal:{warn_id}",
            )
        ]
        for warn_id, label in items
    ]
    if include_activity:
        rows.append(
            _row(
                InlineKeyboardButton(
                    text="📉 Апелляция по активности",
                    callback_data="life:appeal",
                )
            )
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
        _row(
            InlineKeyboardButton(text="✅ Простить", callback_data=f"usr:forgive:{tg_id}"),
            InlineKeyboardButton(text="🔄 Обновить", callback_data=f"usr:status:{tg_id}"),
        ),
    ]
    if owner_view:
        rows.append(
            _row(
                InlineKeyboardButton(text="❄️ Freeze 7д", callback_data=f"usr:freeze:{tg_id}:7"),
                InlineKeyboardButton(text="❄️ Freeze 14д", callback_data=f"usr:freeze:{tg_id}:14"),
            )
        )
        rows.append(
            _row(
                InlineKeyboardButton(text="☀️ Unfreeze", callback_data=f"usr:unfreeze:{tg_id}"),
                InlineKeyboardButton(
                    text="🛡 Иммунитет 14д", callback_data=f"usr:renewimmunity:{tg_id}:14"
                ),
            )
        )
    rows.append(_row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")))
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
                InlineKeyboardButton(text="📈 Активность T", callback_data="set:prompt:rule_activity_t"),
                InlineKeyboardButton(text="🛡 Иммунитет", callback_data="set:prompt:rule_immunity_days"),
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
                InlineKeyboardButton(text="🧠 Реакции", callback_data="set:prompt:rule_reaction_pair_cap"),
                InlineKeyboardButton(text="🙏 /thanks", callback_data="set:prompt:rule_thanks_pair_max"),
            ),
            _row(
                InlineKeyboardButton(text="↩️ Сброс", callback_data="set:reset"),
            ),
        ]
    rows.append(_row(InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[_row(InlineKeyboardButton(text="Отмена", callback_data="nav:menu"))]
    )
