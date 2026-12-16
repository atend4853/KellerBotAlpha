"""Служебные команды: /help, /docs, /profile, /stats."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.database.models import utcnow
from bot.keyboards import back_to_menu, docs_menu
from bot.services.activity import (
    ACTIVE_DAYS,
    activity_threshold,
    recompute_active_score,
)
from bot.services.economy import get_today_stats, message_reward_for
from bot.services.lifecycle import (
    ADAPTATION_DAYS,
    FREEZE_COOLDOWN_DAYS,
    FREEZE_MAX_DAYS,
    FREEZE_MIN_DAYS,
    WARNING_DAYS,
    activity_status_lines,
    freeze_days_left,
)
from bot.services.rules import Rules, get_rules
from bot.services.timeutils import to_local
from bot.services.users import get_or_create_user, is_frozen_now
from bot.services.warns import (
    WARN_LIFETIME,
    WARN_LIMIT,
    pending_warn_appeals_for_user,
    sync_warn_count,
)
from bot.ui import DIVIDER, bar, field, hint, num, ratio_indicator, user_label

router = Router(name="commands")


def _threshold_mode(rules: Rules) -> str:
    return "вручную" if rules.activity_t > 0 else "авто по медиане"


def build_help_text(rules: Rules, *, admin: bool, owner: bool) -> str:
    """Мини-гайд по ролям с актуальными правилами."""
    lines = [
        "🧭 <b>Мини-гайд по командам</b>",
        DIVIDER,
        "<b>👥 Участники</b>",
        "🚀 /start — регистрация и главное меню",
        "👤 /profile — профиль, баллы, активность и статусы",
        "📊 /stats — CP за сегодня и прогресс активности",
        "🙏 /thanks — ответом на сообщение: +0.5 CP автору",
        "📝 /appeal — апелляция по активности или на конкретный варн",
        f"❄️ /freeze [дни] — бесплатная заморозка на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней",
        "📘 /docs — подробная документация по ролям",
        "🧭 /help — этот мини-гайд",
        "",
        "<b>Как заработать баллы</b>",
        f"• 💬 Сообщения от {rules.min_message_chars} символов, кулдаун {rules.cooldown_seconds} сек.",
        f"• 🧠/🔥 и /thanks — соцбонусы до {num(rules.social_daily_cap)} CP в сутки.",
        "• 🧪 SP начисляет админ за работу в научной теме.",
        "",
        hint(
            f"Норма участия — активность за {ACTIVE_DAYS} дней. Сейчас порог T "
            f"{num(rules.activity_t) if rules.activity_t > 0 else 'считается автоматически'}. "
            "Соцбонусы в активность не входят."
        ),
    ]
    if admin:
        lines += [
            "",
            "<b>⚙️ Админы</b>",
            "Используй кнопки в /status, /users, /warnlist, /exclusions, /settings.",
            "Команды: /report, /status @user, /grant cp|sp @user ±N, /warn, /unwarn, /setwarns, /clearwarns, /warnappeals, /forgive, /adduser, /deluser, /kick, /ban, /audit.",
        ]
    if owner:
        lines += [
            "",
            "<b>🔐 Системные админы</b>",
            "В /settings есть кнопки для изменения правил. Команды /setactivity, /setimmunity, /freeze, /unfreeze, /renewimmunity тоже работают.",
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
                "👤 <b>/profile</b> — кошелёк и «заработано» SP/CP, активность 14д, индикатор SP/CP, статусы.",
                "📊 <b>/stats</b> — прогресс за сегодня и активность за 14 дней.",
                "🙏 <b>/thanks</b> — ответь на сообщение участника, автор получит +0.5 CP (лимиты пары).",
                "📝 <b>/appeal</b> — апелляция по предупреждению активности или на конкретный варн; админы получают уведомление.",
                f"❄️ <b>/freeze [дни]</b> — заморозка на {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней, 1 раз в {FREEZE_COOLDOWN_DAYS} дней.",
                "🧭 <b>/help</b> — короткий гайд. <b>/docs</b> — эта документация.",
                "",
                "<b>Как считается активность</b>",
                f"• Active_Score_14d = Σ min(CP за текст за день, 5) + SP за день за {ACTIVE_DAYS} дней.",
                "• Соцбонусы (реакции и /thanks) в активность не входят.",
                "• Порог T: до 20 участников — 5; дальше median − 5, зажатая в 5…10.",
                f"• Сейчас T задан {'вручную' if rules.activity_t > 0 else 'автоматически'}.",
                "",
                "<b>Жизненный цикл</b>",
                f"• 🛡 Иммунитет новичка — {rules.immunity_days} дней после регистрации.",
                f"• 📉 Ниже порога — предупреждение и {WARNING_DAYS} дней на восстановление.",
                "• 📝 Если не успел — /appeal (по активности или на варн) или /freeze; окончательное решение принимает админ.",
                f"• ❄️ После заморозки — {ADAPTATION_DAYS} дней адаптации без проверки.",
                "• 🔍 Закон первой научной работы: напоминание на 21-й день, предупреждение на 30-й, кандидат на 37-й. Нужно ≥ 3 SP.",
                "• 🔇 Мягкий пинг тишины: 6 дней без оплаченных сообщений, один пинг на период.",
                "",
                "<b>Индикатор SP/CP</b>",
                "• 🟢 40/60–60/40 — сбалансированный вклад.",
                "• 🟡 20/80–80/20 — рабочий диапазон.",
                "• 🔴 сильнее 80/20 — выраженный перекос.",
                "• Это визуальная подсказка: штрафов за перекос нет.",
                "",
                "<b>Варны</b>",
                f"• Выдаёт админ вручную; варн живёт {WARN_LIFETIME.days} дней.",
                f"• Больше {WARN_LIMIT} активных варнов — кандидат на исключение.",
                "• /appeal — выбери активный варн и опиши, почему его стоит снять.",
                "• Одна апелляция на варн; админы получают уведомление в ЛС.",
                "",
                hint("Кнопки под сообщениями позволяют открыть профиль, статистику и документацию без ввода команд."),
            ]
        )
    if section == "admins" and admin:
        return "\n".join(
            [
                "📘 <b>Документация: админы</b>",
                DIVIDER,
                "📨 <b>/report</b> — ручной отчёт по активности 14д и статусам участников.",
                "🚨 <b>/exclusions</b> — кандидаты по активности и по варнам.",
                "👥 <b>/users</b> — список участников с пагинацией и быстрым поиском.",
                "🔎 <b>/status @user</b> — карточка участника и кнопки действий.",
                "🎁 <b>/grant cp|sp @user ±N [причина]</b> — плюс в «заработано», минус только с кошелька.",
                "✅ <b>/forgive @user</b> — снять предупреждение/кандидата и дать 7 дней адаптации.",
                (
                    f"⚠️ <b>/warn /unwarn /setwarns /clearwarns</b> — варны на "
                    f"{WARN_LIFETIME.days} дней, порог > {WARN_LIMIT}."
                ),
                "📝 <b>/warnappeals</b> — апелляции на варны: снять варн или отклонить; кнопки есть и в уведомлении.",
                "🚫 <b>/kick @user</b> — удалить из группы; 🔒 <b>/ban @user</b> — запретить возврат.",
                "➕ <b>/adduser</b> / 🗑 <b>/deluser</b> — управление записью в БД.",
                "📜 <b>/audit [user] [kind] [days]</b> — журнал операций: фильтры по участнику, типу, периоду; пагинация.",
                "⚙️ <b>/settings</b> — просмотр текущих правил (изменение только системным админам).",
                "",
                "<b>Активность и рекомендации</b>",
                "• Шарки раз в сутки проверяет Active_Score_14d и присылает предупреждение участнику.",
                "• Через 14 дней низкой активности участник становится кандидатом; админам приходит уведомление.",
                "• /freeze и /unfreeze доступны системным админам; участник также может заморозиться сам.",
                "• Кандидат — только рекомендация: варн, кик и бан применяет админ вручную.",
                "",
                "<b>SP за работы</b>",
                "Опубликуй файл в научной теме с подписью:",
                "<code>Автор: @username - статья - 15 SP</code>",
                "Тип: статья/отрывок (можно «отрезок»). Сумму задаёт админ.",
                "",
                hint("В карточке /status можно нажимать кнопки варнов, грантов, прощения, kick/ban без ручного ввода."),
            ]
        )
    if section == "owners" and owner:
        return "\n".join(
            [
                "📘 <b>Документация: системные админы</b>",
                DIVIDER,
                "🔐 <b>/settings</b> — просмотр и изменение правил кнопками или командами.",
                "📈 Активность: /setactivity N (0 — авто по медиане), /setimmunity.",
                "🛡 Защита: /renewimmunity @user [дни].",
                "❄️ Заморозка: /freeze @user [дни], /unfreeze @user.",
                "💬 CP: /setcooldown, /setminchars, /setcap text|social, /setpair reaction|thanks.",
                "↩️ Сброс: /resetsettings.",
                "💾 Бэкап: /backup — копия data/bot.db приходит в личные сообщения.",
                "",
                "<b>Жизненный цикл</b>",
                f"• Иммунитет — {rules.immunity_days} дней.",
                f"• Предупреждение — {WARNING_DAYS} дней, затем кандидат для админов.",
                f"• Заморозка — {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней, 1 раз в {FREEZE_COOLDOWN_DAYS} дней.",
                f"• После заморозки — {ADAPTATION_DAYS} дней адаптации.",
                "• Порог T учитывает только активность; админы входят в N и медиану, но не в кандидаты.",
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
    await sync_warn_count(session, user, now=now)
    score = await recompute_active_score(session, user, now=now)
    _, activity_t = await activity_threshold(session, now=now, rules=rules)
    await session.commit()

    lines = [
        f"👤 <b>{user_label(user.full_name, user.username)}</b>",
        DIVIDER,
        field("🧪", "SP", f"{num(user.sp_balance)} на кошельке · {num(user.sp_earned)} заработано"),
        field("💬", "CP", f"{num(user.cp_balance)} на кошельке · {num(user.cp_earned)} заработано"),
        f"⚖️ {ratio_indicator(user.cp_earned, user.sp_earned)}",
        field("📈", f"Активность за {ACTIVE_DAYS} дней", f"{num(score)} / порог {num(activity_t)}"),
        f"   {bar(score, activity_t)}",
        field("📝", "Работы", f"статей {user.articles_count}, отрывков {user.excerpts_count}"),
        field("📅", "В сообществе с", f"{to_local(user.first_seen_at, settings.timezone):%d.%m.%Y}"),
    ]

    statuses: list[str] = []
    if is_owner_id(user.tg_id):
        statuses.append("🔐 системный админ")
    elif user.is_admin:
        statuses.append("👑 администратор")
    if is_admin_id(user.tg_id):
        statuses.append("🛡 проверка активности не применяется")
    if is_frozen_now(user, now=now):
        if user.frozen_until is not None:
            statuses.append(
                f"❄️ заморозка до {to_local(user.frozen_until, settings.timezone):%d.%m.%Y}"
            )
        else:
            statuses.append("❄️ заморозка")
    if user.immunity_until and user.immunity_until > now:
        statuses.append(
            f"🛡 иммунитет новичка до {to_local(user.immunity_until, settings.timezone):%d.%m.%Y}"
        )
    if user.activity_grace_until and user.activity_grace_until > now:
        statuses.append(
            f"🌱 адаптация до {to_local(user.activity_grace_until, settings.timezone):%d.%m.%Y}"
        )
    warns = int(user.warn_count or 0)
    if warns > 0:
        statuses.append(f"⚠️ варнов: {warns}")
    if warns > WARN_LIMIT:
        statuses.append("🚨 кандидат на исключение по варнам")
    for record in await pending_warn_appeals_for_user(session, user, now=now):
        requested = record.appeal_requested_at
        when = (
            f" от {to_local(requested, settings.timezone):%d.%m.%Y}"
            if requested is not None
            else ""
        )
        statuses.append(f"📝 апелляция на варн #{record.id}{when}")
    statuses += activity_status_lines(
        user,
        score=score,
        threshold=activity_t,
        now=now,
    )

    if statuses:
        lines += ["", "<b>Статусы</b>", *[f"• {item}" for item in statuses]]

    freeze_left = freeze_days_left(user, now=now)
    if freeze_left > 0:
        lines.append(
            field("❄️", "Повторная заморозка", f"через {freeze_left} дн.")
        )

    lines += [
        "",
        hint(
            f"Активность считается за {ACTIVE_DAYS} дней: min(CP за текст, 5) + SP. "
            "Соцбонусы не входят, баллы за это не списываются."
        ),
        hint(
            f"Ниже порога — предупреждение и {WARNING_DAYS} дней на восстановление. "
            f"/appeal — апелляция, /freeze — заморозка {FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дней."
        ),
        hint(
            f"Варны — отдельный ручной инструмент: {WARN_LIFETIME.days} дней, "
            f"порог — больше {WARN_LIMIT}. /appeal — апелляция на конкретный варн."
        ),
    ]
    return "\n".join(lines), back_to_menu()


def _render_stats(
    user,
    rules: Rules,
    messages_today: int,
    cp_today: float,
    score: float,
    activity_t: float,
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
            f"<b>Активность за {ACTIVE_DAYS} дней</b>",
            f"📈 {bar(score, activity_t)} {num(score)}/{num(activity_t)}",
            field("🎯", "Порог T", f"{num(activity_t)} ({_threshold_mode(rules)})"),
            "",
            "<b>Вклад за всё время</b>",
            field("💬", "CP", num(user.cp_earned)),
            field("🧪", "SP", num(user.sp_earned)),
            f"⚖️ {ratio_indicator(user.cp_earned, user.sp_earned)}",
            "",
            hint(f"Кулдаун — {rules.cooldown_seconds} сек, минимум {rules.min_message_chars} символов."),
        ]
    )


async def build_stats_view(session: AsyncSession, tg_user, *, rules: Rules | None = None):
    user, _ = await get_or_create_user(session, tg_user)
    rules = rules or await get_rules(session)
    messages_today, cp_today = await get_today_stats(session, user)
    now = utcnow()
    score = await recompute_active_score(session, user, now=now)
    _, activity_t = await activity_threshold(session, now=now, rules=rules)
    await session.commit()
    return (
        _render_stats(
            user,
            rules,
            messages_today,
            cp_today,
            score,
            activity_t,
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
