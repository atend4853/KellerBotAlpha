"""Админские команды: статусы, отчёты и правила сообщества."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.types import (
    User as TgUser,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, is_owner_id, settings
from bot.database.models import Operation, User, WarnRecord, utcnow
from bot.keyboards import (
    cancel_keyboard,
    settings_menu,
    user_actions,
)
from bot.services.activity import (
    activity_threshold,
    recompute_active_score,
    score_map,
)
from bot.services.audit import (
    AUDIT_DEFAULT_LIMIT,
    OPERATION_KIND_LABELS,
    OPERATION_KINDS,
    count_operations,
    list_operations,
)
from bot.services.backup import MAX_BACKUP_BYTES, create_backup
from bot.services.grants import grant_points, parse_amount
from bot.services.lifecycle import (
    ADAPTATION_DAYS,
    FREEZE_COOLDOWN_DAYS,
    FREEZE_MAX_DAYS,
    FREEZE_MIN_DAYS,
    WARNING_DAYS,
    activity_status_lines,
    collect_activity_overview,
    forgive_user,
    freeze_user,
    protection_reason,
    unfreeze_user,
)
from bot.services.reports import (
    MAX_MESSAGE_LENGTH,
    build_activity_report,
)
from bot.services.rules import (
    Rules,
    get_rules,
    reset_rules,
    update_rule,
    validate_rule_value,
)
from bot.services.timeutils import to_local
from bot.services.users import delete_user, get_or_create_user, is_frozen_now
from bot.services.warns import (
    APPEAL_ACCEPTED,
    APPEAL_DECLINED,
    APPEAL_PENDING,
    WARN_LIFETIME,
    WARN_LIMIT,
    WarnResult,
    active_warn_map,
    active_warn_records,
    add_warn,
    clear_warns,
    exclusion_candidates,
    pending_warn_appeals,
    revoke_warn,
    set_warns,
    sync_warn_count,
)
from bot.ui import DIVIDER, bar, field, hint, num, ratio_indicator, user_label

router = Router(name="admin")
logger = logging.getLogger(__name__)

USERS_PAGE_SIZE = 8


class FindState(StatesGroup):
    user = State()


class SettingState(StatesGroup):
    value = State()


class AuditState(StatesGroup):
    page = State()


SETTING_PROMPTS: dict[str, tuple[str, str]] = {
    "rule_activity_t": (
        "📈 Порог активности T",
        "Введи число, например 7. Значение 0 — авто по медиане",
    ),
    "rule_immunity_days": ("🛡 Иммунитет", "Введи целое число дней, например 14"),
    "rule_cooldown_seconds": ("⏱ Кулдаун", "Введи секунды, например 90"),
    "rule_min_message_chars": ("✍️ Минимум символов", "Введи целое число, например 25"),
    "rule_text_daily_cap": ("📈 Потолок текста", "Введи CP в сутки, например 13"),
    "rule_social_daily_cap": ("🤝 Потолок соцбонусов", "Введи CP в сутки, например 3"),
    "rule_reaction_pair_cap": ("🧠 Реакции от пары", "Введи CP в сутки, например 1"),
    "rule_thanks_pair_max": ("🙏 /thanks от пары", "Введи число раз в сутки, например 2"),
}


class IsAdmin(BaseFilter):
    """Обычные админы и владельцы."""

    async def __call__(self, event, **kwargs) -> bool:  # type: ignore[override]
        user = getattr(event, "from_user", None)
        return bool(user and is_admin_id(user.id))


class IsOwner(BaseFilter):
    """Только владельцы, которым можно менять правила."""

    async def __call__(self, event, **kwargs) -> bool:  # type: ignore[override]
        user = getattr(event, "from_user", None)
        return bool(user and is_owner_id(user.id))


def _args(message: Message) -> list[str]:
    return (message.text or "").split()[1:]


async def _find_user(
    session: AsyncSession,
    query: str,
    message: Message,
) -> User | None:
    """Ищет участника по reply, @username, id или числовому Telegram ID."""
    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None:
        return await session.scalar(
            select(User).where(User.tg_id == replied.from_user.id)
        )

    raw = query.strip()
    if not raw:
        return None
    if raw.lower().startswith("id") and raw[2:].isdigit():
        raw = raw[2:]
    if raw.isdigit():
        return await session.scalar(select(User).where(User.tg_id == int(raw)))
    if raw.startswith("@"):
        raw = raw[1:]
    return await session.scalar(
        select(User).where(func.lower(User.username) == raw.lower())
    )


async def _target_and_tail(
    session: AsyncSession,
    message: Message,
    args: list[str],
) -> tuple[User | None, list[str]]:
    """Достаёт цель из reply/аргумента и хвост аргументов как причину."""
    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None:
        query, tail = "", args
    else:
        query, tail = (args[0] if args else ""), (args[1:] if args else [])
    return await _find_user(session, query, message), tail


async def _notify_exclusion(bot: Bot | None, target: User, count: int) -> int:
    """Рассылает админам рекомендацию исключить участника."""
    if bot is None:
        return 0

    ref = f"@{target.username}" if target.username else f"id{target.tg_id}"
    reason = escape(target.warning_reason or "не указана")
    text = (
        "🚨 <b>Кандидат на исключение</b>\n"
        f"{DIVIDER}\n"
        f"👤 {user_label(target.full_name, target.username)} · <code>{ref}</code>\n"
        f"⚠️ Варнов: <b>{count}</b> (порог: больше {WARN_LIMIT})\n"
        f"📝 Последняя причина: {reason}\n\n"
        "Решение за админом: /clearwarns — снять варны, /kick — удалить из группы, "
        "/ban — запретить возврат, /deluser — удалить из БД."
    )

    sent = 0
    for admin_id in dict.fromkeys((*settings.admin_ids, *settings.owner_ids)):
        try:
            await bot.send_message(admin_id, text)
            sent += 1
        except TelegramAPIError:
            continue
    return sent


async def _bad(message: Message, title: str, detail: str) -> None:
    await message.reply(f"⚠️ <b>{title}</b>\n{DIVIDER}\n{detail}")


async def _done(message: Message, title: str, *lines: str) -> None:
    text = f"✅ <b>{title}</b>\n{DIVIDER}\n" + "\n".join(lines)
    await message.reply(text)


def _human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.1f} КБ"
    return f"{size} Б"


async def send_db_backup(bot: Bot, owner_id: int) -> tuple[bool, str]:
    """Создаёт копию SQLite-базы и отправляет её владельцу в личные сообщения."""
    try:
        path = await create_backup()
    except Exception:
        logger.exception("Не удалось создать резервную копию базы")
        return False, "Не удалось создать резервную копию базы."

    size = path.stat().st_size
    if size > MAX_BACKUP_BYTES:
        path.unlink(missing_ok=True)
        return False, (
            "Файл базы больше 50 МБ — Telegram не примет его. "
            "Сделай копию на сервере."
        )

    caption = (
        "💾 <b>Резервная копия базы</b>\n"
        f"{DIVIDER}\n"
        f"📦 <code>{escape(path.name)}</code>\n"
        f"🗓 {to_local(utcnow(), settings.timezone):%d.%m.%Y %H:%M} · "
        f"{_human_size(size)}"
    )
    try:
        await bot.send_document(
            owner_id,
            FSInputFile(path, filename=path.name),
            caption=caption,
        )
    except TelegramAPIError as exc:
        logger.exception("Не удалось отправить резервную копию владельцу %s", owner_id)
        return False, f"Копия создана, но отправить её не удалось: {exc}"
    return True, path.name


def _flags(admin: bool | None = None, owner: bool | None = None, tg_id: int = 0) -> tuple[bool, bool]:
    if admin is None:
        admin = is_admin_id(tg_id)
    if owner is None:
        owner = is_owner_id(tg_id)
    return admin, owner


async def _send_or_edit(
    target: Message | CallbackQuery,
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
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


@router.message(Command("report"), IsAdmin())
async def cmd_report(message: Message, session: AsyncSession) -> None:
    """Ручной отчёт по активности 14д запросившему админу."""
    chunks = await build_activity_report(session)
    for chunk in chunks:
        await message.answer(chunk)


@router.message(Command("backup"), IsOwner())
async def cmd_backup(message: Message, bot: Bot) -> None:
    """Создаёт копию базы и отправляет её владельцу в личные сообщения."""
    tg_user = message.from_user
    if tg_user is None:
        return

    ok, detail = await send_db_backup(bot, tg_user.id)
    if not ok:
        await _bad(message, "Бэкап не отправлен", escape(detail))
        return

    if message.chat.type != "private":
        await message.reply(
            "✅ <b>Бэкап отправлен в личные сообщения</b>\n"
            f"{DIVIDER}\n"
            f"📦 <code>{escape(detail)}</code>"
        )


def _format_user(
    index: int,
    user: User,
    now: datetime,
    rules: Rules,
    activity_t: float,
) -> str:
    lines = [
        f"<b>{index}. {user_label(user.full_name, user.username)}</b> "
        f"<code>id {user.tg_id}</code>",
        f"   💬 CP {num(user.cp_earned)} (кошелёк {num(user.cp_balance)}) · "
        f"🧪 SP {num(user.sp_earned)} (кошелёк {num(user.sp_balance)})",
        f"   📈 Активность 14д {num(user.active_score_14d)}/{num(activity_t)} · "
        f"статей {user.articles_count}, отрывков {user.excerpts_count}",
        f"   ⚖️ {ratio_indicator(user.cp_earned, user.sp_earned)}",
    ]

    statuses: list[str] = []
    if is_owner_id(user.tg_id):
        statuses.append("🔐 системный админ")
    elif user.is_admin:
        statuses.append("👑 админ")
    if is_frozen_now(user, now=now):
        if user.frozen_until is not None:
            statuses.append(
                f"❄️ заморозка до {to_local(user.frozen_until, settings.timezone):%d.%m}"
            )
        else:
            statuses.append("❄️ заморозка")
    if user.immunity_until and user.immunity_until > now:
        statuses.append(
            f"🛡 иммунитет до {to_local(user.immunity_until, settings.timezone):%d.%m}"
        )
    if user.activity_grace_until and user.activity_grace_until > now:
        statuses.append(
            f"🌱 адаптация до {to_local(user.activity_grace_until, settings.timezone):%d.%m}"
        )
    warns = int(user.warn_count or 0)
    if warns > 0:
        statuses.append(f"⚠️ варнов {warns}")
    if warns > WARN_LIMIT:
        statuses.append("🚨 на исключение по варнам")
    reason = protection_reason(user, now=now, rules=rules)
    if reason == "admin":
        statuses.append("🛡 без проверки активности")
    elif user.active_score_14d + 1e-9 < activity_t:
        statuses.append("📉 ниже порога")
    statuses += activity_status_lines(
        user,
        score=user.active_score_14d,
        threshold=activity_t,
        now=now,
    )
    if statuses:
        lines.append("   " + " · ".join(statuses))

    lines.append(f"   С нами с {to_local(user.first_seen_at, settings.timezone):%d.%m.%Y}")
    return "\n".join(lines)


async def build_users_page(
    session: AsyncSession,
    page: int,
    *,
    page_size: int = USERS_PAGE_SIZE,
    rules: Rules | None = None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    rules = rules or await get_rules(session)
    total = int(await session.scalar(select(func.count(User.id))) or 0)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(page, pages - 1))

    users = (
        await session.scalars(
            select(User)
            .order_by(User.cp_earned.desc(), User.id)
            .offset(page * page_size)
            .limit(page_size)
        )
    ).all()

    header = (
        f"👥 <b>Участники</b>\n"
        f"{DIVIDER}\n"
        f"Страница <b>{page + 1}/{pages}</b> · всего <b>{total}</b>"
    )
    if not users:
        return header + "\n\nПока никто не зарегистрирован — первый /start создаст профиль.", None

    now = utcnow()
    _, activity_t = await activity_threshold(session, now=now, rules=rules)
    scores = await score_map(session, now=now)
    warns = await active_warn_map(session, now=now)
    blocks: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    for offset, user in enumerate(users):
        user.active_score_14d = scores.get(user.id, 0.0)
        user.warn_count = warns.get(user.id, 0)
        blocks.append(
            _format_user(
                page * page_size + offset + 1,
                user,
                now,
                rules,
                activity_t,
            )
        )
        label = f"{page * page_size + offset + 1}. {user.full_name[:18]}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"usr:status:{user.tg_id}")])
    text = header + "\n\n" + "\n\n".join(blocks)

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀", callback_data=f"users:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶", callback_data=f"users:{page + 1}"))
    rows.append(nav)
    rows.append(
        [
            InlineKeyboardButton(text="🔎 Найти", callback_data="nav:status"),
            InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu"),
        ]
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("users", "all"), IsAdmin())
async def cmd_users(message: Message, session: AsyncSession) -> None:
    rules = await get_rules(session)
    text, markup = await build_users_page(session, 0, rules=rules)
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("users:"), IsAdmin())
async def on_users_page(callback: CallbackQuery, session: AsyncSession) -> None:
    raw_page = (callback.data or "").partition(":")[2]
    try:
        page = int(raw_page)
    except ValueError:
        page = 0

    rules = await get_rules(session)
    text, markup = await build_users_page(session, page, rules=rules)
    await _send_or_edit(callback, text, markup=markup)


def _audit_amount(op: Operation) -> str:
    parts: list[str] = []
    if op.cp_amount:
        sign = "+" if op.cp_amount > 0 else "-"
        parts.append(f"{sign}{num(abs(op.cp_amount))} CP")
    if op.sp_amount:
        sign = "+" if op.sp_amount > 0 else "-"
        parts.append(f"{sign}{num(abs(op.sp_amount))} SP")
    return " · ".join(parts) if parts else "без сумм"


async def _audit_build(
    session: AsyncSession,
    *,
    user_id: int | None,
    kind: str | None,
    since: datetime | None,
    page: int = 0,
) -> tuple[list[str], InlineKeyboardMarkup | None, int, int]:
    """Формирует список операций: (сообщения, клавиатура, страница, страниц)."""
    total = await count_operations(session, user_id=user_id, kind=kind, since=since)
    pages = max(1, (total + AUDIT_DEFAULT_LIMIT - 1) // AUDIT_DEFAULT_LIMIT)
    page = max(0, min(page, pages - 1))
    entries = await list_operations(
        session,
        user_id=user_id,
        kind=kind,
        since=since,
        limit=AUDIT_DEFAULT_LIMIT,
        offset=page * AUDIT_DEFAULT_LIMIT,
    )

    header = "\n".join(
        [
            "📜 <b>Журнал операций</b>",
            DIVIDER,
            f"Всего операций: <b>{total}</b>",
            f"Показано: <b>{len(entries)}</b> · страница <b>{page + 1}/{pages}</b>",
        ]
    )
    if user_id is not None:
        target = await session.get(User, user_id)
        header += "\n" + (
            f"👤 Участник: <b>{user_label(target.full_name, target.username) if target else f'id {user_id}'}</b>"
        )
    if kind:
        header += "\n" + f"🏷 Тип: <b>{OPERATION_KIND_LABELS.get(kind, kind)}</b>"
    if since is not None:
        header += "\n" + f"🗓 С: {to_local(since, settings.timezone):%d.%m.%Y %H:%M}"

    lines: list[str] = []
    for op in entries:
        actor_id = op.source_user_id
        actor = await session.get(User, actor_id) if actor_id is not None else None
        target = await session.get(User, op.user_id)
        actor_label = user_label(actor.full_name, actor.username) if actor else "система"
        target_label = (
            user_label(target.full_name, target.username) if target else f"id {op.user_id}"
        )
        kind_label = OPERATION_KIND_LABELS.get(op.kind, str(op.kind))
        lines.append(
            f"• <code>id {op.id}</code> · {actor_label} → {target_label} · {kind_label} · "
            f"{_audit_amount(op)} · {escape(op.comment or '—')} · "
            f"{to_local(op.created_at, settings.timezone):%d.%m.%Y %H:%M}"
        )
    if not lines:
        lines = [header, "", "🔎 Ничего не найдено по заданным фильтрам."]

    messages: list[str] = []
    current = header
    for line in lines:
        if len(current) + len(line) + 1 > MAX_MESSAGE_LENGTH:
            messages.append(current)
            current = f"📜 <b>Журнал операций</b> (продолжение)\n{DIVIDER}\n" + line
        else:
            current = f"{current}\n{line}"
    messages.append(current)

    markup: InlineKeyboardMarkup | None = None
    nav: list[InlineKeyboardButton] = []
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="◀", callback_data=f"audit:p:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="▶", callback_data=f"audit:p:{page + 1}"))
    if nav:
        markup = InlineKeyboardMarkup(inline_keyboard=[nav])

    return messages, markup, page, pages


@router.message(Command("audit"), IsAdmin())
async def cmd_audit(message: Message, session: AsyncSession, state: FSMContext) -> None:
    """Журнал операций: /audit [user] [kind] [days]."""
    args = _args(message)
    kind_raw = args[1] if len(args) > 1 else (args[0] if args else "")
    user_raw = "" if (args and args[0] in OPERATION_KINDS) else (args[0] if args else "")

    user = None
    if user_raw:
        user = await _find_user(session, user_raw, message)

    kind = kind_raw if kind_raw in OPERATION_KINDS else None
    if len(args) > 1 and not kind:
        await _bad(
            message,
            "Неизвестный тип операции",
            f"Тип должен быть одним из: {', '.join(OPERATION_KINDS)}.",
        )
        return

    days: int | None = None
    since: datetime | None = None
    if len(args) > 2:
        try:
            days = int(args[2])
        except ValueError:
            await _bad(message, "Период", "Период — целое число дней, например 7.")
            return
        if days < 1:
            await _bad(message, "Период", "Период — целое число дней, например 7.")
            return
        since = utcnow() - timedelta(days=days)

    await state.set_state(AuditState.page)
    await state.update_data(
        user_id=user.id if user else None,
        kind=kind,
        days=days,
        page=0,
    )
    messages, markup, _, _ = await _audit_build(
        session,
        user_id=user.id if user else None,
        kind=kind,
        since=since,
        page=0,
    )
    await message.answer(messages[0], reply_markup=markup)
    for chunk in messages[1:]:
        await message.answer(chunk)


@router.callback_query(F.data.startswith("audit:p:"), IsAdmin())
async def on_audit_page(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    """Пагинация журнала операций: страница хранятся в FSM."""
    raw_page = (callback.data or "").partition(":")[2]
    try:
        page = max(0, int(raw_page))
    except ValueError:
        page = 0

    data = await state.get_data()
    user_id = data.get("user_id")
    kind = data.get("kind")
    days = data.get("days")

    messages, markup, new_page, _pages = await _audit_build(
        session,
        user_id=user_id,
        kind=kind,
        since=utcnow() - timedelta(days=int(days)) if days else None,
        page=page,
    )
    await state.update_data(page=new_page)
    await _send_or_edit(callback, messages[0], markup=markup)
    for chunk in messages[1:]:
        await callback.message.answer(chunk)
    await callback.answer()


async def build_status_card(
    session: AsyncSession,
    target: User,
    *,
    viewer_id: int = 0,
    rules: Rules | None = None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    rules = rules or await get_rules(session)
    now = utcnow()
    await sync_warn_count(session, target, now=now)
    score = await recompute_active_score(session, target, now=now)
    _, activity_t = await activity_threshold(session, now=now, rules=rules)

    lines = [
        f"🔎 <b>{user_label(target.full_name, target.username)}</b>",
        DIVIDER,
        field("🆔", "Telegram ID", f"<code>{target.tg_id}</code>"),
        field(
            "💬",
            "CP",
            f"{num(target.cp_balance)} кошелёк · {num(target.cp_earned)} заработано",
        ),
        field(
            "🧪",
            "SP",
            f"{num(target.sp_balance)} кошелёк · {num(target.sp_earned)} заработано",
        ),
        field(
            "📝",
            "Работы",
            f"статей {target.articles_count}, отрывков {target.excerpts_count}",
        ),
        field("📈", "Активность 14д", f"{num(score)} / порог {num(activity_t)}"),
        f"   {bar(score, activity_t)}",
        f"⚖️ {ratio_indicator(target.cp_earned, target.sp_earned)}",
    ]

    statuses: list[str] = []
    if is_owner_id(target.tg_id):
        statuses.append("🔐 системный админ")
    elif target.is_admin:
        statuses.append("👑 администратор")
    if is_frozen_now(target, now=now):
        if target.frozen_until is not None:
            statuses.append(
                f"❄️ заморозка до {to_local(target.frozen_until, settings.timezone):%d.%m.%Y}"
            )
        else:
            statuses.append("❄️ заморозка")
    if target.immunity_until and target.immunity_until > now:
        statuses.append(
            f"🛡 иммунитет до {to_local(target.immunity_until, settings.timezone):%d.%m.%Y}"
        )
    if target.activity_grace_until and target.activity_grace_until > now:
        statuses.append(
            f"🌱 адаптация до {to_local(target.activity_grace_until, settings.timezone):%d.%m.%Y}"
        )
    warns = int(target.warn_count or 0)
    if warns > 0:
        statuses.append(f"⚠️ варнов: {warns}")
    if warns > WARN_LIMIT:
        statuses.append("🚨 кандидат на исключение по варнам")
    reason = protection_reason(target, now=now, rules=rules)
    if reason == "admin":
        statuses.append("🛡 проверка активности не применяется")
    elif score + 1e-9 < activity_t:
        statuses.append("📉 ниже порога активности")
    statuses += activity_status_lines(
        target,
        score=score,
        threshold=activity_t,
        now=now,
    )
    if statuses:
        lines += ["", "<b>Метки</b>", *[f"• {item}" for item in statuses]]

    records = await active_warn_records(session, target, now=now)
    if records:
        lines += ["", "<b>Активные варны</b>"]
        for record in records:
            reason = escape(" ".join((record.reason or "без причины").split()))
            line = (
                f"• <code>#{record.id}</code> · {reason} · "
                f"до {to_local(record.expires_at, settings.timezone):%d.%m.%Y}"
            )
            if record.appeal_status == APPEAL_PENDING:
                line += " · 📝 апелляция"
            elif record.appeal_status == APPEAL_ACCEPTED:
                line += " · ✅ апелляция одобрена"
            elif record.appeal_status == APPEAL_DECLINED:
                line += " · ❌ апелляция отклонена"
            lines.append(line)

    lines += [
        "",
        field(
            "📅",
            "В сообществе с",
            f"{to_local(target.first_seen_at, settings.timezone):%d.%m.%Y}",
        ),
        field(
            "🕒",
            "Последняя активность",
            f"{to_local(target.last_seen_at, settings.timezone):%d.%m.%Y}",
        ),
    ]
    if is_admin_id(viewer_id):
        lines.append("")
        lines.append(hint("Используй кнопки ниже или команды: /grant, /warn, /kick, /ban."))
    markup = user_actions(target.tg_id, owner_view=is_owner_id(viewer_id)) if is_admin_id(viewer_id) else None
    return "\n".join(lines), markup


async def _resolve_status_target(
    session: AsyncSession, message: Message, args: list[str]
) -> User | None:
    target = await _find_user(session, args[0] if args else "", message)
    if target is None and message.from_user is not None and not args and message.reply_to_message is None:
        target = await _find_user(session, str(message.from_user.id), message)
    return target


@router.message(Command("status"), IsAdmin())
async def cmd_status(message: Message, session: AsyncSession, state: FSMContext) -> None:
    """Подробный статус участника: по username, ID, ответом на сообщение или кнопкой."""
    args = _args(message)
    target = await _resolve_status_target(session, message, args)
    if target is None:
        await state.set_state(FindState.user)
        await message.answer(
            "🔎 <b>Поиск участника</b>\n"
            f"{DIVIDER}\n"
            "Отправь @username, числовой ID или перешли/ответь сообщением.\n\n"
            + hint("Можно написать просто username без @."),
            reply_markup=cancel_keyboard(),
        )
        return
    text, markup = await build_status_card(
        session, target, viewer_id=message.from_user.id if message.from_user else 0
    )
    await message.answer(text, reply_markup=markup)


def _settings_text(rules: Rules) -> str:
    activity = f"T {num(rules.activity_t)}"
    if rules.activity_t <= 0:
        activity += " (авто по медиане)"
    return "\n".join(
        [
            "🔐 <b>Правила сообщества</b>",
            DIVIDER,
            "<b>Норма участия</b>",
            field("📈", "Активность 14д", activity),
            "Единственная норма: Active_Score_14d. Периодных норм CP/SP нет.",
            "",
            "<b>Жизненный цикл</b>",
            field("🛡", "Иммунитет новичка", f"{rules.immunity_days} дн."),
            field("📉", "Предупреждение", f"{WARNING_DAYS} дней на восстановление"),
            field(
                "❄️",
                "Заморозка",
                f"{FREEZE_MIN_DAYS}–{FREEZE_MAX_DAYS} дн., 1 раз в {FREEZE_COOLDOWN_DAYS} дн.",
            ),
            field("🌱", "Адаптация после заморозки", f"{ADAPTATION_DAYS} дн."),
            "",
            "<b>Варны</b>",
            field("⚠️", "Кандидат на исключение", f"больше {WARN_LIMIT} активных"),
            field("⏳", "Срок варна", f"{WARN_LIFETIME.days} дней"),
            "/warn @user [причина] · /unwarn @user · /setwarns @user N",
            "/clearwarns @user — снять все варны",
            "/warnappeals — апелляции на варны: снять или отклонить",
            "",
            "<b>CP за общение</b>",
            field("⏱", "Кулдаун", f"{rules.cooldown_seconds} сек"),
            field("✍️", "Минимум символов", str(rules.min_message_chars)),
            field("📈", "Потолок текста", f"{num(rules.text_daily_cap)} CP/сутки"),
            field("🤝", "Потолок соцбонусов", f"{num(rules.social_daily_cap)} CP/сутки"),
            field("🧠", "Реакции от пары", f"{num(rules.reaction_pair_cap)} CP/сутки"),
            field("🙏", "Благодарности от пары", f"{rules.thanks_pair_max} раз/сутки"),
            "",
            "<b>Команды системного админа</b>",
            "/setactivity 7 · /setimmunity 14 · /renewimmunity @user [дни]",
            "/setcooldown 90 · /setminchars 25",
            "/setcap text 13 · /setcap social 3",
            "/setpair reaction 1 · /setpair thanks 2",
            "/freeze @user [дни] · /unfreeze @user · /forgive @user · /resetsettings",
            "",
            hint("Все изменения вступают в силу сразу, перезапуск не нужен."),
        ]
    )


async def _settings_view(session: AsyncSession, *, viewer_id: int) -> tuple[str, InlineKeyboardMarkup]:
    rules = await get_rules(session)
    owner = is_owner_id(viewer_id)
    text = _settings_text(rules)
    if not owner:
        text += "\n\n" + hint("Режим просмотра: менять правила могут только системные админы.")
    return text, settings_menu(owner=owner)


@router.message(Command("settings", "setting"), IsAdmin())
async def cmd_settings(message: Message, session: AsyncSession) -> None:
    text, markup = await _settings_view(session, viewer_id=message.from_user.id if message.from_user else 0)
    await message.answer(text, reply_markup=markup)


@router.message(Command("grant"), IsAdmin())
async def cmd_grant(message: Message, session: AsyncSession) -> None:
    """Начисляет или списывает CP/SP: /grant cp @user 10, /grant sp @user -3."""
    args = _args(message)
    usage = (
        "/grant cp @user 10 [причина] · /grant sp @user -3 [причина]\n"
        "Или ответом на сообщение участника: /grant cp -2 [причина]"
    )
    if len(args) < 2 or args[0].lower() not in {"cp", "sp"}:
        await _bad(message, "Формат команды", usage)
        return

    currency = args[0].lower()
    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None:
        query = ""
        amount_raw = args[1]
        comment = " ".join(args[2:])
    else:
        if len(args) < 3:
            await _bad(message, "Формат команды", usage)
            return
        query = args[1]
        amount_raw = args[2]
        comment = " ".join(args[3:])

    target = await _find_user(session, query, message)
    if target is None:
        await _bad(
            message,
            "Участник не найден",
            "Укажи @username, id Telegram или ответь командой на сообщение участника.",
        )
        return

    try:
        amount = parse_amount(amount_raw)
    except ValueError as exc:
        await _bad(message, "Неверная сумма", str(exc))
        return

    tg_actor = message.from_user
    if tg_actor is None:
        return
    actor, _ = await get_or_create_user(session, tg_actor)

    result = await grant_points(
        session,
        receiver=target,
        owner=actor,
        currency=currency,
        amount=amount,
        comment=comment,
        chat_id=getattr(message.chat, "id", None),
        message_id=getattr(message, "message_id", None),
    )
    await session.commit()

    label = "CP" if result.currency == "cp" else "SP"
    action = "начислено" if result.amount > 0 else "списано"
    if result.amount == 0:
        action = "списано нечего"
    if result.amount > 0:
        hint_text = (
            "Плюс учтён в CP-норме; дневные потолки не затронуты."
            if result.currency == "cp"
            else "Плюс учтён в SP-норме; счётчики работ не меняются."
        )
    else:
        hint_text = "Минус списан только с кошелька: «заработано» и нормы не изменены."
    await _done(
        message,
        f"{label} {action}: {num(abs(result.amount))}",
        user_label(target.full_name, target.username),
        field("💰", "Баланс", num(result.balance)),
        field("📈", "Заработано", num(result.earned)),
        hint(hint_text),
    )


async def _set_rule(
    target: Message | CallbackQuery,
    session: AsyncSession,
    key: str,
    raw: str,
    label: str,
) -> None:
    try:
        value = await update_rule(session, key, raw)
    except ValueError as exc:
        msg = f"⚠️ <b>Не удалось изменить правило</b>\n{DIVIDER}\n{escape(str(exc))}"
        if isinstance(target, CallbackQuery):
            await target.answer(str(exc), show_alert=True)
            return
        await target.reply(msg)
        return
    await session.commit()
    text = f"✅ <b>{label}: {escape(str(value))}</b>\n{DIVIDER}\n" + hint(
        "Правило сохранено и уже действует."
    )
    if isinstance(target, CallbackQuery):
        msg = target.message
        if isinstance(msg, Message):
            await msg.answer(text)
        await target.answer("Сохранено")
        return
    await target.reply(text)


@router.message(Command("setactivity"), IsOwner())
async def cmd_setactivity(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    if len(args) != 1:
        await _bad(
            message,
            "Формат команды",
            "/setactivity 7 — порог активности 14 дней, 0 — авто по медиане",
        )
        return
    await _set_rule(
        message, session, "rule_activity_t", args[0], "Порог активности 14д"
    )


@router.message(Command("setimmunity"), IsOwner())
async def cmd_setimmunity(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    if len(args) != 1:
        await _bad(message, "Формат команды", "/setimmunity 14")
        return
    await _set_rule(message, session, "rule_immunity_days", args[0], "Защита новичка")


@router.message(Command("renewimmunity"), IsOwner())
async def cmd_renewimmunity(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None and args:
        query, days_raw = "", args[0]
    elif args:
        query, days_raw = args[0], args[1] if len(args) > 1 else ""
    else:
        await _bad(
            message,
            "Формат команды",
            "/renewimmunity @user [дни] или ответом: /renewimmunity 7",
        )
        return

    target = await _find_user(session, query, message)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или id.")
        return

    rules = await get_rules(session)
    days_raw = days_raw or str(rules.immunity_days)
    try:
        days = int(validate_rule_value("rule_immunity_days", days_raw))
    except ValueError as exc:
        await _bad(message, "Неверный срок", str(exc))
        return

    target.immunity_until = utcnow() + timedelta(days=days)
    await session.commit()
    await _done(
        message,
        f"Защита обновлена: {days} дн.",
        user_label(target.full_name, target.username),
        hint("Участник снова не проверяется по активности на этот срок."),
    )


@router.message(Command("setcooldown"), IsOwner())
async def cmd_setcooldown(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    if len(args) != 1:
        await _bad(message, "Формат команды", "/setcooldown 90")
        return
    await _set_rule(message, session, "rule_cooldown_seconds", args[0], "Кулдаун")


@router.message(Command("setminchars"), IsOwner())
async def cmd_setminchars(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    if len(args) != 1:
        await _bad(message, "Формат команды", "/setminchars 25")
        return
    await _set_rule(message, session, "rule_min_message_chars", args[0], "Минимум символов")


@router.message(Command("setcap"), IsOwner())
async def cmd_setcap(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    keys = {"text": "rule_text_daily_cap", "social": "rule_social_daily_cap"}
    if len(args) != 2 or args[0].lower() not in keys:
        await _bad(message, "Формат команды", "/setcap text 13 или /setcap social 3")
        return
    await _set_rule(
        message, session, keys[args[0].lower()], args[1], f"Потолок {args[0].upper()}"
    )


@router.message(Command("setpair"), IsOwner())
async def cmd_setpair(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    keys = {"reaction": "rule_reaction_pair_cap", "thanks": "rule_thanks_pair_max"}
    if len(args) != 2 or args[0].lower() not in keys:
        await _bad(
            message,
            "Формат команды",
            "/setpair reaction 1 или /setpair thanks 2",
        )
        return
    await _set_rule(
        message, session, keys[args[0].lower()], args[1], f"Пара: {args[0]}"
    )


@router.message(Command("resetsettings"), IsOwner())
async def cmd_resetsettings(message: Message, session: AsyncSession) -> None:
    await reset_rules(session)
    await session.commit()
    await _done(message, "Правила сброшены", hint("Теперь снова работают дефолты из .env."))


async def _warn_actor(message: Message, session: AsyncSession) -> User | None:
    tg_actor = message.from_user
    if tg_actor is None:
        return None
    actor, _ = await get_or_create_user(session, tg_actor)
    return actor


def _warn_lines(result: WarnResult, target: User, reason: str = "") -> list[str]:
    lines = [
        user_label(target.full_name, target.username),
        field("⚠️", "Активных варнов", f"{result.before} → {result.after}"),
        hint(f"Варн живёт {WARN_LIFETIME.days} дней, затем перестаёт считаться."),
    ]
    if reason:
        lines.append(field("📝", "Причина", escape(reason)))
    return lines


def _crossed_line(sent: int) -> str:
    return f"🚨 Больше {WARN_LIMIT}: рекомендация отправлена {sent} админам."


@router.message(Command("warn"), IsAdmin())
async def cmd_warn(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target, tail = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return
    if is_owner_id(target.tg_id):
        await _bad(message, "Нельзя выдать варн", "Системного админа трогать нельзя.")
        return

    actor = await _warn_actor(message, session)
    if actor is None:
        return
    reason = " ".join(tail)
    result = await add_warn(session, target=target, actor=actor, reason=reason)
    await session.commit()

    lines = _warn_lines(result, target, reason)
    if result.crossed:
        lines.append(
            _crossed_line(
                await _notify_exclusion(getattr(message, "bot", None), target, result.after)
            )
        )
    await _done(message, "Варн выдан", *lines)


@router.message(Command("unwarn"), IsAdmin())
async def cmd_unwarn(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target, _ = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return

    actor = await _warn_actor(message, session)
    if actor is None:
        return
    result = await revoke_warn(session, target=target, actor=actor)
    await session.commit()
    await _done(
        message,
        "Варн снят",
        user_label(target.full_name, target.username),
        field("⚠️", "Активных варнов", f"{result.before} → {result.after}"),
        hint("Снят самый свежий активный варн."),
    )


@router.message(Command("setwarns"), IsAdmin())
async def cmd_setwarns(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target, tail = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return
    if not tail:
        await _bad(message, "Формат команды", "/setwarns @user N [причина]")
        return
    try:
        count = int(tail[0])
    except ValueError:
        await _bad(message, "Неверное число", "Количество варнов должно быть целым.")
        return
    if count < 0:
        await _bad(message, "Неверное число", "Количество варнов не может быть отрицательным.")
        return

    actor = await _warn_actor(message, session)
    if actor is None:
        return
    reason = " ".join(tail[1:])
    result = await set_warns(session, target=target, actor=actor, count=count, reason=reason)
    await session.commit()

    lines = _warn_lines(result, target, reason)
    if result.crossed:
        lines.append(
            _crossed_line(
                await _notify_exclusion(getattr(message, "bot", None), target, result.after)
            )
        )
    await _done(message, "Варны обновлены", *lines)


@router.message(Command("clearwarns"), IsAdmin())
async def cmd_clearwarns(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target, _ = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return

    actor = await _warn_actor(message, session)
    if actor is None:
        return
    result = await clear_warns(session, target=target, actor=actor)
    await session.commit()
    await _done(
        message,
        "Все варны сняты",
        user_label(target.full_name, target.username),
        field("⚠️", "Активных варнов", f"{result.before} → 0"),
        hint("Кандидат на исключение по варнам снят."),
    )


async def build_warnlist_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup | None]:
    now = utcnow()
    users = (await session.scalars(select(User).order_by(User.warn_count.desc(), User.id))).all()
    for user in users:
        await sync_warn_count(session, user, now=now)
    await session.commit()
    warned = [user for user in users if user.warn_count > 0]
    appeals = await pending_warn_appeals(session, now=now)
    appeal_counts: dict[int, int] = {}
    for appeal in appeals:
        appeal_counts[appeal.user.id] = appeal_counts.get(appeal.user.id, 0) + 1

    header = (
        f"⚠️ <b>Активные варны</b>\n{DIVIDER}\n"
        f"Срок: {WARN_LIFETIME.days} дней · порог: больше {WARN_LIMIT} · "
        f"📝 апелляций: <b>{len(appeals)}</b>"
    )
    if not warned:
        return header + "\n\nВарнов нет.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")]]
        )

    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    for user in warned[:12]:
        expires = await session.scalar(
            select(func.min(WarnRecord.expires_at)).where(
                WarnRecord.user_id == user.id,
                WarnRecord.revoked_at.is_(None),
                WarnRecord.expires_at > now,
            )
        )
        until = to_local(expires, settings.timezone).strftime("%d.%m %H:%M") if expires else "?"
        mark = " 🚨" if user.warn_count > WARN_LIMIT else ""
        appeals_mark = (
            f" · 📝 {appeal_counts[user.id]}"
            if appeal_counts.get(user.id)
            else ""
        )
        lines.append(
            f"• {user_label(user.full_name, user.username)} — "
            f"<b>{user.warn_count}</b>{mark}{appeals_mark} · до {until}"
        )
        rows.append(
            [InlineKeyboardButton(text=f"🔎 {user.full_name[:20]}", callback_data=f"usr:status:{user.tg_id}")]
        )
    if appeals:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📝 Апелляции ({len(appeals)})",
                    callback_data="nav:warnappeals",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")])
    return header + "\n\n" + "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def build_warn_appeals_view(
    session: AsyncSession,
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Список апелляций на варны с кнопками решения."""
    now = utcnow()
    appeals = await pending_warn_appeals(session, now=now)
    header = (
        f"📝 <b>Апелляции на варны</b>\n{DIVIDER}\n"
        f"На рассмотрении: <b>{len(appeals)}</b>"
    )
    if not appeals:
        return header + "\n\nАктивных апелляций нет.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")]]
        )

    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    for appeal in appeals[:12]:
        record = appeal.record
        user = appeal.user
        reason = escape(" ".join((record.reason or "без причины").split()))
        text = escape(" ".join((record.appeal_text or "без текста").split()))[:200]
        lines.append(
            f"• <b>#{record.id}</b> {user_label(user.full_name, user.username)} · "
            f"варн до {to_local(record.expires_at, settings.timezone):%d.%m.%Y}\n"
            f"   📝 Варн: {reason}\n"
            f"   💬 Апелляция: {text}"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ Снять #{record.id}",
                    callback_data=f"warn:resolve:{record.id}:accept",
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"warn:resolve:{record.id}:decline",
                ),
            ]
        )
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")])
    return header + "\n\n" + "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("warnappeals", "appeals"), IsAdmin())
async def cmd_warnappeals(message: Message, session: AsyncSession) -> None:
    text, markup = await build_warn_appeals_view(session)
    await message.answer(text, reply_markup=markup)


@router.message(Command("warnlist", "warns"), IsAdmin())
async def cmd_warnlist(message: Message, session: AsyncSession) -> None:
    text, markup = await build_warnlist_view(session)
    await message.answer(text, reply_markup=markup)


async def _group_action_user(bot: Bot | None, target: User, *, permanent: bool) -> tuple[bool, str]:
    if bot is None or settings.group_id is None:
        return False, "Проверь GROUP_ID и доступ Шарки к группе."
    if is_owner_id(target.tg_id):
        return False, "Системного админа трогать нельзя."
    try:
        await bot.ban_chat_member(settings.group_id, target.tg_id)
        if not permanent:
            await bot.unban_chat_member(settings.group_id, target.tg_id)
    except TelegramAPIError as exc:
        return False, str(exc)
    return True, ""


async def _group_action(message: Message, session: AsyncSession, *, permanent: bool) -> None:
    args = _args(message)
    target, _ = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return

    actor_id = message.from_user.id if message.from_user else 0
    if target.tg_id == actor_id:
        await _bad(message, "Нельзя применить к себе", "Выбери другого участника.")
        return
    ok, err = await _group_action_user(getattr(message, "bot", None), target, permanent=permanent)
    if not ok:
        await _bad(
            message,
            "Не удалось изменить участника",
            "Проверь, что Шарки — администратор группы с правом банить. " + escape(err[:180]),
        )
        return

    title = "Доступ в группу закрыт" if permanent else "Участник удалён из группы"
    extra = (
        "Снова попасть в группу можно только по новой ссылке."
        if permanent
        else "При желании он сможет вернуться по ссылке."
    )
    await _done(
        message,
        title,
        user_label(target.full_name, target.username),
        field("🆔", "Telegram ID", str(target.tg_id)),
        hint(extra + " Запись в БД остаётся; для очистки есть /deluser."),
    )


@router.message(Command("kick"), IsAdmin())
async def cmd_kick(message: Message, session: AsyncSession) -> None:
    await _group_action(message, session, permanent=False)


@router.message(Command("ban"), IsAdmin())
async def cmd_ban(message: Message, session: AsyncSession) -> None:
    await _group_action(message, session, permanent=True)


async def build_exclusions_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup | None]:
    overview = await collect_activity_overview(session)
    warn_candidates = await exclusion_candidates(session)

    lines = [
        "🚨 <b>Кандидаты на исключение</b>",
        DIVIDER,
        (
            f"🎯 Активность 14д · порог <b>{num(overview.threshold)}</b> · "
            f"в расчёте N <b>{overview.n}</b>"
        ),
        "",
        f"🔴 По активности: <b>{len(overview.candidates)}</b>",
        f"⚠️ По варнам: <b>{len(warn_candidates)}</b>",
    ]
    rows: list[list[InlineKeyboardButton]] = []

    def _add_user_row(user: User, icon: str) -> None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{icon} {user.full_name[:20]}",
                    callback_data=f"usr:status:{user.tg_id}",
                )
            ]
        )

    if overview.candidates:
        for entry in overview.candidates[:12]:
            lines.append(
                f"• {user_label(entry.user.full_name, entry.user.username)} — "
                f"акт. <b>{num(entry.score)}</b> · "
                f"{ratio_indicator(entry.user.cp_earned, entry.user.sp_earned)}"
            )
            _add_user_row(entry.user, "🔴")
    else:
        lines.append("• По активности сейчас чисто.")

    if overview.appealed:
        lines += ["", f"📝 <b>Апелляции на рассмотрении</b> ({len(overview.appealed)})"]
        for entry in overview.appealed[:8]:
            lines.append(
                f"• {user_label(entry.user.full_name, entry.user.username)} — "
                f"акт. <b>{num(entry.score)}</b>"
            )
            _add_user_row(entry.user, "📝")

    if warn_candidates:
        lines += ["", f"⚠️ <b>Больше {WARN_LIMIT} варнов</b>"]
        for user in warn_candidates[:12]:
            lines.append(
                f"• {user_label(user.full_name, user.username)} — "
                f"варнов <b>{int(user.warn_count or 0)}</b>"
            )
            _add_user_row(user, "⚠️")

    lines += [
        "",
        hint(
            "Это рекомендации: Шарки никого не исключает сам. "
            "Варн, кик и бан применяет админ вручную; /forgive снимает предупреждение."
        ),
    ]
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="nav:menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("exclusions", "toexclude"), IsAdmin())
async def cmd_exclusions(message: Message, session: AsyncSession) -> None:
    text, markup = await build_exclusions_view(session)
    await message.answer(text, reply_markup=markup)


@router.message(Command("forgive"), IsAdmin())
async def cmd_forgive(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target, _ = await _target_and_tail(session, message, args)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return
    had = await forgive_user(session, target)
    await session.commit()
    if not had:
        await _done(
            message,
            "Снимать нечего",
            user_label(target.full_name, target.username),
            hint("У участника нет предупреждения или апелляции по активности."),
        )
        return
    await _done(
        message,
        "Предупреждение снято",
        user_label(target.full_name, target.username),
        hint(f"Дальше {ADAPTATION_DAYS} дней адаптации без проверки активности."),
    )


@router.message(Command("freeze"), IsOwner())
async def cmd_freeze(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target = await _find_user(session, args[0] if args else "", message)
    self_service = (
        target is None
        and message.reply_to_message is None
        and (not args or args[0].lstrip("+-").isdigit())
    )
    if target is None and not self_service:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return

    if self_service:
        # Владелец тоже участник: без цели /freeze оформляет заморозку себе.
        target, _ = await get_or_create_user(session, message.from_user)
        raw_days = args[0] if args else str(FREEZE_MIN_DAYS)
    else:
        raw_days = args[1] if len(args) > 1 else str(FREEZE_MIN_DAYS)

    try:
        days = int(raw_days)
        until = await freeze_user(
            session,
            target,
            days=days,
            by_admin=not self_service,
        )
    except ValueError as exc:
        await _bad(message, "Неверный срок", str(exc))
        return
    await session.commit()
    await _done(
        message,
        f"Заморозка на {days} дн.",
        user_label(target.full_name, target.username),
        field("📅", "До", f"{to_local(until, settings.timezone):%d.%m.%Y}"),
        hint(f"После выхода — {ADAPTATION_DAYS} дней адаптации без проверки."),
    )


@router.message(Command("unfreeze"), IsOwner())
async def cmd_unfreeze(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target = await _find_user(session, args[0] if args else "", message)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return
    try:
        await unfreeze_user(session, target)
    except ValueError as exc:
        await _bad(message, "Не удалось снять заморозку", str(exc))
        return
    await session.commit()
    await _done(
        message,
        "Заморозка снята",
        user_label(target.full_name, target.username),
        hint(f"Дальше {ADAPTATION_DAYS} дней адаптации без проверки."),
    )


async def _telegram_user_for_add(message: Message, raw: str) -> TgUser | None:
    """Собирает TelegramUser из reply, numeric ID или @username через bot API."""
    replied = message.reply_to_message
    if replied is not None and replied.from_user is not None:
        return replied.from_user

    value = raw.strip()
    if value.lower().startswith("id"):
        value = value[2:]
    if value.isdigit():
        tg_id = int(value)
        return TgUser(id=tg_id, is_bot=False, first_name=f"Участник {tg_id}")

    if value.startswith("@"):
        bot = getattr(message, "bot", None)
        if bot is None:
            return None
        try:
            chat = await bot.get_chat(value)
        except Exception:
            return None
        return TgUser(
            id=chat.id,
            is_bot=False,
            first_name=getattr(chat, "first_name", None) or value[1:],
            username=getattr(chat, "username", None),
        )
    return None


@router.message(Command("adduser"), IsAdmin())
async def cmd_adduser(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    tg_user = await _telegram_user_for_add(message, args[0] if args else "")
    if tg_user is None:
        await _bad(
            message,
            "Не удалось найти участника",
            "Ответь на сообщение, укажи idTelegram или @username, доступный Шарки.",
        )
        return

    exists = await session.scalar(select(User.id).where(User.tg_id == tg_user.id))
    if exists is not None:
        await _bad(message, "Уже в базе", f"ID <code>{tg_user.id}</code> уже зарегистрирован.")
        return

    user, _ = await get_or_create_user(session, tg_user)
    await session.commit()
    await _done(
        message,
        "Участник добавлен",
        user_label(user.full_name, user.username),
        field("🆔", "Telegram ID", str(user.tg_id)),
    )


@router.message(Command("deluser"), IsAdmin())
async def cmd_deluser(message: Message, session: AsyncSession) -> None:
    args = _args(message)
    target = await _find_user(session, args[0] if args else "", message)
    if target is None:
        await _bad(message, "Участник не найден", "Укажи @username или ответь на сообщение.")
        return
    if message.from_user is not None and target.tg_id == message.from_user.id:
        await _bad(message, "Нельзя удалить себя", "Удаление собственного профиля запрещено.")
        return
    if is_owner_id(target.tg_id):
        await _bad(message, "Нельзя удалить системного админа", "Сначала убери ID из OWNER_IDS.")
        return

    user_id = target.id
    tg_id = target.tg_id
    await delete_user(session, target)
    await session.commit()
    await _done(
        message,
        "Участник удалён из БД",
        f"ID <code>{user_id}</code> · Telegram <code>{tg_id}</code>",
        hint("История операций и варны удалены; чужие операции с ним обезличены."),
    )
