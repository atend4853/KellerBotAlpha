"""Служебные команды: /help, /profile, /stats."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.database.models import utcnow
from bot.keyboards import back_to_menu, docs_menu
from bot.services.activity import activity_threshold, recompute_active_score
from bot.services.economy import (
    balance_ratio,
    get_today_stats,
    get_window_totals,
    message_reward_for,
)
from bot.services.periods import current_window
from bot.services.rules import Rules, get_rules
from bot.services.timeutils import to_local
from bot.services.warns import WARN_LIFETIME, WARN_LIMIT, sync_warn_count
from bot.services.users import get_or_create_user, is_frozen_now
from bot.ui import DIVIDER, balance_status, bar, field, hint, num, user_label

router = Router(name="commands")


def build_help_text(rules: Rules, *, admin: bool, owner: bool) -> str:
    """Мини-гайд по ролям с актуальными правилами."""
    lines = [
        "🧭 <b>Мини-гайд по командам</b>",
        DIVIDER,
        "<b>👥 Участники</b>",
        "🚀 /start — регистрация и главное меню",
        "👤 /profile — профиль, баллы, нормы и статусы",
        "📊 /stats — CP за сегодня и прогресс",
        "💱 /exchange — обмен SP ↔ CP (1 SP = 3 CP)",
        "🙏 /thanks — ответом на сообщение: +0.5 CP автору",
        "📘 /docs — подробная документация по ролям",
        "🧭 /help — этот мини-гайд",
        "",
        "<b>Как заработать баллы</b>",
        f"• 💬 Сообщения от {rules.min_message_chars} символов, кулдаун {rules.cooldown_seconds} сек.",
        f"• 🧠/🔥 и /thanks — соцбонусы до {num(rules.social_daily_cap)} CP в сутки.",
        "• 🧪 SP начисляет админ за работу в научной теме.",
        "",
        hint(
            f"Потолок: {num(rules.text_daily_cap)} CP за текст + {num(rules.social_daily_cap)} CP за активность. "
            f"Норма за {rules.norm_days} дн.: CP {num(rules.cp_norm)}, SP {num(rules.sp_norm)}; "
            f"баланс CP_ratio + SP_ratio ≥ {rules.balance_threshold:g}."
        ),
    ]
    if admin:
        lines += [
            "",
            "<b>⚙️ Админы</b>",
            "Используй кнопки в /status, /users, /warnlist, /exclusions, /settings.",
            "Команды тоже работают: /report, /status @user, /grant cp|sp @user ±N, /warn, /unwarn, /setwarns, /clearwarns, /adduser, /deluser, /kick, /ban, /audit.",
        ]
    if owner:
        lines += [
            "",
            "<b>🔐 Системные админы</b>",
            "В /settings есть кнопки для изменения правил. Команды /set..., /freeze, /unfreeze, /renewimmunity тоже работают.",
            "💾 /backup — копия базы придёт в личные сообщения.",
        ]
    return "\n".join(lines)


def build_docs_text(section: str, rules: Rules, *, admin: bool, owner: bool) -> str:
    if section == "users":
        return "\n".join(
            [
                "📘 <b>Документация: участники</b>",
                DIVIDER,
                "🚀 <b>/start</b> — регистрация, главное меню, быстрые кнопки.",
                "👤 <b>/profile</b> — кошелёк/заработано SP и CP, нормы, активность 14д, статусы.",
                "📊 <b>/stats</b> — прогресс за сегодня, следующая награда за сообщение, нормы.",
                "💱 <b>/exchange</b> — обмен SP ↔ CP: 1 SP = 3 CP. Меняется только кошелёк.",
                "🙏 <b>/thanks</b> — ответь на сообщение участника, автор получит +0.5 CP (лимиты пары).",
                "🧭 <b>/help</b> — короткий гайд. <b>/docs</b> — эта подробная документация.",
                "",
                "<b>Как считается норма</b>",
                f"• Сообщения от {rules.min_message_chars} символов дают CP с кулдауном {rules.cooldown_seconds} сек.",
                f"• Дневной потолок: {num(rules.text_daily_cap)} CP за текст + {num(rules.social_daily_cap)} CP за соцбонусы.",
                (
                    f"• За период {rules.norm_days} дн.: CP {num(rules.cp_norm)}, "
                    f"SP {num(rules.sp_norm)}."
                ),
                (
                    "• Балансовая норма: CP_ratio + SP_ratio ≥ "
                    f"{rules.balance_threshold:g}, где ratio = min(факт / норма, 1)."
                ),
                "• Нельзя закрыть норму только сообщениями или только работами: нужны оба направления.",
                "• Обмен и автоконвертация не меняют «заработано», нормы и активность — только кошелёк.",
                "• Active_Score_14d — справочная метрика: не меняет CP/SP.",
                "",
                hint("Кнопки под сообщениями позволяют открыть профиль, статистику и документацию без ввода команд."),
            ]
        )
    if section == "admins" and admin:
        return "\n".join(
            [
                "📘 <b>Документация: админы</b>",
                DIVIDER,
                "📨 <b>/report</b> — отчёт по нормам сейчас.",
                "👥 <b>/users</b> — список участников с пагинацией и быстрым поиском.",
                "🔎 <b>/status @user</b> — карточка участника и кнопки действий.",
                "🎁 <b>/grant cp|sp @user ±N [причина]</b> — плюс в заработано/нормы, минус только с кошелька.",
                (
                    f"⚠️ <b>/warn /unwarn /setwarns /clearwarns</b> — варны на "
                    f"{WARN_LIFETIME.days} дней, порог > {WARN_LIMIT}."
                ),
                "🚫 <b>/kick @user</b> — удалить из группы; 🔒 <b>/ban @user</b> — запретить возврат.",
                "➕ <b>/adduser</b> / 🗑 <b>/deluser</b> — управление записью в БД.",
                "📜 <b>/audit [user] [kind] [days]</b> — журнал операций: фильтры по участнику, типу, периоду; пагинация.",
                "⚙️ <b>/settings</b> — просмотр текущих правил (изменение только системным админам).",
                "",
                "<b>Отчёт и рекомендации</b>",
                "• Каждые 5 дней бот присылает отчёт по фиксированным окнам.",
                "• Кандидаты на выбывание — только рекомендация: варн, кик и бан применяет админ вручную.",
                "• Формальное основание: два периода подряд ниже баланса или активность ниже T.",
                "",
                "<b>SP за работу</b>",
                "Опубликуй файл в научной теме с подписью:",
                "<code>Автор: @username - статья - 15 SP</code>",
                "Тип: статья/отрывок (можно «отрезок»). Сумму задаёт админ.",
                "",
                hint("В карточке /status можно нажимать кнопки варнов, грантов, kick/ban без ручного ввода."),
            ]
        )
    if section == "owners" and owner:
        return "\n".join(
            [
                "📘 <b>Документация: системные админы</b>",
                DIVIDER,
                "🔐 <b>/settings</b> — просмотр и изменение правил кнопками или командами.",
                "🎯 Нормы: /setnorm cp|sp, /setperiod, /setbalance, /setactivity.",
                "💱 Автоконвертация: /setautoconvert on|off.",
                "🚦 Контроль: /setstrict on|off.",
                "🛡 Защита: /setimmunity, /renewimmunity @user [дни].",
                "❄️ Заморозка: /freeze @user [дни], /unfreeze @user.",
                "💬 CP: /setcooldown, /setminchars, /setcap text|social, /setpair reaction|thanks.",
                "🗓 Отчёты: /setreport, /setreporttime, /resetsettings.",
                "💾 Бэкап: /backup — копия data/bot.db приходит в личные сообщения.",
                "",
                hint("Правила сохраняются в bot_settings и применяются сразу, перезапуск не нужен."),
            ]
        )
    return build_docs_text("users", rules, admin=admin, owner=owner)


@router.message(Command("help"))
async def cmd_help(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    rules = await get_rules(session)
    admin = is_admin_id(tg_user.id)
    owner = is_owner_id(tg_user.id)
    await message.answer(
        build_help_text(rules, admin=admin, owner=owner),
        reply_markup=docs_menu(admin=admin, owner=owner),
    )


@router.message(Command("docs", "doc"))
async def cmd_docs(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    rules = await get_rules(session)
    admin = is_admin_id(tg_user.id)
    owner = is_owner_id(tg_user.id)
    await message.answer(
        build_docs_text("users", rules, admin=admin, owner=owner),
        reply_markup=docs_menu(admin=admin, owner=owner),
    )


async def build_profile_view(session: AsyncSession, tg_user, *, rules: Rules | None = None):
    user, _ = await get_or_create_user(session, tg_user)
    rules = rules or await get_rules(session)
    now = utcnow()
    window = await current_window(
        session, now=now, interval=rules.norm_days, tz_name=settings.timezone
    )
    period_cp, period_sp = await get_window_totals(
        session, user, window.start, window.end
    )
    ratio = balance_ratio(period_cp, period_sp, rules.cp_norm, rules.sp_norm)
    await sync_warn_count(session, user, now=now)
    score = await recompute_active_score(session, user, now=now)
    _, activity_t = await activity_threshold(session, now=now, rules=rules)
    await session.commit()

    lines = [
        f"👤 <b>{user_label(user.full_name, user.username)}</b>",
        DIVIDER,
        field("🧪", "SP", f"{num(user.sp_balance)} на кошельке · {num(user.sp_earned)} заработано"),
        field("💬", "CP", f"{num(user.cp_balance)} на кошельке · {num(user.cp_earned)} заработано"),
        field("📈", "Активность за 14 дней", f"{num(score)} / порог {num(activity_t)}"),
        field("📝", "Работы", f"статей {user.articles_count}, отрывков {user.excerpts_count}"),
        field("📅", "В сообществе с", f"{to_local(user.first_seen_at, settings.timezone):%d.%m.%Y}"),
        "",
        f"<b>Норма за {rules.norm_days} дн. ({window.label})</b>",
        f"💬 CP {bar(period_cp, rules.cp_norm)} {num(period_cp)}/{num(rules.cp_norm)}",
        f"🧪 SP {bar(period_sp, rules.sp_norm)} {num(period_sp)}/{num(rules.sp_norm)}",
        field(
            "⚖️",
            "Баланс",
            f"{ratio * 100:.0f}% / порог {rules.balance_threshold * 100:g}%",
        ),
        field("🚦", "Статус", balance_status(ratio, rules.balance_threshold)),
    ]

    statuses: list[str] = []
    if is_owner_id(user.tg_id):
        statuses.append("🔐 системный админ")
    elif user.is_admin:
        statuses.append("👑 администратор")
    if is_frozen_now(user, now=now):
        if user.frozen_until is not None:
            statuses.append(
                f"❄️ заморозка до {to_local(user.frozen_until, settings.timezone):%d.%m.%Y}"
            )
        else:
            statuses.append("❄️ заморозка")
    if user.immunity_until and user.immunity_until > now:
        statuses.append(f"🛡 иммунитет новичка до {to_local(user.immunity_until, settings.timezone):%d.%m.%Y}")
    warns = int(user.warn_count or 0)
    if warns > 0:
        statuses.append(f"⚠️ варнов: {warns}")
    if warns > WARN_LIMIT:
        statuses.append("🚨 кандидат на исключение")
    if statuses:
        lines += ["", "<b>Статусы</b>", *[f"• {item}" for item in statuses]]

    lines += [
        "",
        hint(
            f"Варны живут {WARN_LIFETIME.days} дней; порог — больше {WARN_LIMIT}. "
            "Низкая активность только попадает в рекомендации, баллы не меняет."
        ),
        hint("Обмен SP ↔ CP: /exchange (1 SP = 3 CP). Меняется только кошелёк."),
    ]
    return "\n".join(lines), back_to_menu()


def _render_stats(
    user,
    rules: Rules,
    messages_today: int,
    cp_today: float,
    period_cp: float,
    period_sp: float,
    window_label: str,
    ratio: float,
) -> str:
    next_position = messages_today + 1
    next_reward = message_reward_for(next_position)
    remaining = max(rules.text_daily_cap - cp_today, 0.0)
    if next_reward > 0 and remaining > 0:
        next_line = (
            f"⏭ Следующее сообщение: <b>+{num(min(next_reward, remaining))} CP</b> "
            f"(№{next_position} за день)"
        )
    else:
        next_line = "🌙 Дневной лимит за текст исчерпан — завтра начнём заново."

    return "\n".join(
        [
            f"📊 <b>Статистика: {user_label(user.full_name, user.username)}</b>",
            f"<i>{to_local(utcnow(), settings.timezone):%d.%m}</i>",
            DIVIDER,
            field("✉️", "Оплаченных сообщений", str(messages_today)),
            field("🧮", "CP за текст", f"{num(cp_today)} / {num(rules.text_daily_cap)}"),
            f"   {bar(cp_today, rules.text_daily_cap)}",
            field("📉", "До потолка", f"{num(remaining)} CP"),
            "",
            next_line,
            "",
            f"<b>Норма за {rules.norm_days} дней ({window_label})</b>",
            f"💬 CP {bar(period_cp, rules.cp_norm)} {num(period_cp)}/{num(rules.cp_norm)}",
            f"🧪 SP {bar(period_sp, rules.sp_norm)} {num(period_sp)}/{num(rules.sp_norm)}",
            field(
                "⚖️",
                "Баланс",
                f"{ratio * 100:.0f}% / порог {rules.balance_threshold * 100:g}%",
            ),
            field("🚦", "Статус", balance_status(ratio, rules.balance_threshold)),
            "",
            hint(f"Кулдаун — {rules.cooldown_seconds} сек, минимум {rules.min_message_chars} символов."),
        ]
    )


async def build_stats_view(session: AsyncSession, tg_user, *, rules: Rules | None = None):
    user, _ = await get_or_create_user(session, tg_user)
    rules = rules or await get_rules(session)
    messages_today, cp_today = await get_today_stats(session, user)
    now = utcnow()
    window = await current_window(
        session, now=now, interval=rules.norm_days, tz_name=settings.timezone
    )
    period_cp, period_sp = await get_window_totals(
        session, user, window.start, window.end
    )
    ratio = balance_ratio(period_cp, period_sp, rules.cp_norm, rules.sp_norm)
    await session.commit()
    return (
        _render_stats(
            user,
            rules,
            messages_today,
            cp_today,
            period_cp,
            period_sp,
            window.label,
            ratio,
        ),
        back_to_menu(),
    )


@router.message(Command("profile", "me"))
async def cmd_profile(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    text, markup = await build_profile_view(session, tg_user)
    await message.answer(text, reply_markup=markup)


@router.message(Command("stats", "today"))
async def cmd_stats(message: Message, session: AsyncSession) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    text, markup = await build_stats_view(session, tg_user)
    await message.answer(text, reply_markup=markup)
