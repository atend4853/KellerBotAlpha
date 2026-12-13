"""SP: начисление за раШарки, опубликованные админами в научной теме.

Проверка и оценка раШарки происходят вне Шарки. Шарки читает подпись к файлу вида
«Автор: @username · статья · 15 SP» и начисляет указанную сумму SP автору.
Сумма не ограничена таблицей наград: админ указывает её сам.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Operation, OperationKind, User, utcnow
from bot.services.activity import recompute_active_score

ARTICLE = "article"
EXCERPT = "excerpt"

KIND_LABELS: dict[str, str] = {
    ARTICLE: "статья",
    EXCERPT: "отрывок",
}

KIND_REPLY_LABELS: dict[str, str] = {
    ARTICLE: "статью",
    EXCERPT: "отрывок",
}

# Поля подписи разделяются «·», «|», «,», «;» или тире с пробелами.
_SEPARATORS = re.compile(r"[·•|,;]+|\s+[—–-]\s+|\s{2,}")
_AUTHOR_RE = re.compile(
    r"^(?:@(?P<username>[A-Za-z0-9_]{3,32})|id(?P<tg_id>\d+))$",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(r"^(?P<amount>\d+(?:[.,]\d+)?)\s*(?:sp|сп)?$", re.IGNORECASE)
_AUTHOR_PREFIX = re.compile(r"^автор\w*\s*:?\s*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class WorkMark:
    """Разобранная подпись к раШарки."""

    author_ref: str
    kind: str
    amount: float


def _parse_line(line: str) -> WorkMark | None:
    """Пытается разобрать одну строку подписи целиком."""
    author_ref: str | None = None
    kind: str | None = None
    amount: float | None = None

    tokens = [token for token in _SEPARATORS.split(line) if token.strip()]
    if len(tokens) <= 1:
        # Разрешаем писать поля через пробелы: «Автор: @user статья 15».
        tokens = line.split()

    for raw in tokens:
        token = _AUTHOR_PREFIX.sub("", raw.strip()).strip(" \t.:")
        if not token:
            continue
        low = token.lower()

        if author_ref is None:
            if _AUTHOR_RE.match(token):
                author_ref = token
                continue
            # Голый числовой ID до формата раШарки тоже считаем автором.
            if kind is None and token.isdigit() and len(token) >= 5:
                author_ref = f"id{token}"
                continue

        if kind is None:
            if low.startswith("стат"):
                kind = ARTICLE
                continue
            if low.startswith(("отрыв", "отрез")):
                kind = EXCERPT
                continue

        if amount is None:
            match = _AMOUNT_RE.match(token)
            if match is not None:
                amount = float(match.group("amount").replace(",", "."))

    if author_ref is None or kind is None or amount is None or amount <= 0:
        return None
    return WorkMark(author_ref=author_ref, kind=kind, amount=amount)


def parse_caption(caption: str) -> WorkMark | None:
    """Ищет разметку в подписи: подойдёт любая строка целиком.

    Примеры:
        «Автор: @username · статья · 15 SP»
        «Автор: @username - отрывок - 4 SP»
        «автор: id8527094129 — отрезок — 4»
    """
    for line in caption.splitlines():
        mark = _parse_line(line)
        if mark is not None:
            return mark
    return None


async def find_author(session: AsyncSession, ref: str) -> User | None:
    """Ищет автора по «@username» или «id<tg_id>»."""
    match = _AUTHOR_RE.match(ref.strip())
    if match is None:
        return None
    if match.group("tg_id"):
        return await session.scalar(
            select(User).where(User.tg_id == int(match.group("tg_id")))
        )
    username = match.group("username")
    return await session.scalar(
        select(User).where(func.lower(User.username) == username.lower())
    )


async def award_work_sp(
    session: AsyncSession,
    *,
    author: User,
    admin: User,
    mark: WorkMark,
    chat_id: int,
    message_id: int,
) -> Operation | None:
    """Начисляет SP автору за сообщение с раШаркиой.

    Возвращает операцию или None, если за это сообщение уже начисляли.
    """
    already = await session.scalar(
        select(Operation.id).where(
            Operation.kind == OperationKind.SP_AWARD,
            Operation.chat_id == chat_id,
            Operation.message_id == message_id,
        )
    )
    if already is not None:
        return None

    now = utcnow()
    author.sp_earned = round(author.sp_earned + mark.amount, 2)
    author.sp_balance = round(author.sp_balance + mark.amount, 2)
    if (
        author.first_work_done_at is None
        and author.first_work_exempt_at is None
        and author.sp_earned >= 3
    ):
        author.first_work_done_at = now
        author.first_work_reminded_at = None
        author.first_work_warning_at = None
        author.first_work_deadline = None
        author.first_work_candidate_at = None
    if mark.kind == ARTICLE:
        author.articles_count += 1
    else:
        author.excerpts_count += 1

    operation = Operation(
        user_id=author.id,
        source_user_id=admin.id,
        kind=OperationKind.SP_AWARD,
        sp_amount=mark.amount,
        chat_id=chat_id,
        message_id=message_id,
        comment=f"{KIND_LABELS[mark.kind]}: {mark.amount:g} SP",
        created_at=now,
    )
    session.add(operation)
    await session.flush()
    await recompute_active_score(session, author, now=now)
    return operation
