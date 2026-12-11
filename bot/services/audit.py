"""Журнал операций: фильтры и список для /audit.

`/audit` читает таблицу `operations` — источник истины для начислений и
списаний. Здесь же видны исторические записи обмена/автоконвертации, хотя
сами механизмы удалены. Фильтры: участник, тип операции, период (дни).
Пагинация: страницы по 20 записей.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Operation, OperationKind

AUDIT_DEFAULT_LIMIT = 20
AUDIT_MAX_LIMIT = 100

OPERATION_KINDS: tuple[str, ...] = tuple(
    kind.value for kind in OperationKind
)

OPERATION_KIND_LABELS: dict[str, str] = {
    "sp_award": "🧪 SP · статья/отрывок",
    "cp_message": "💬 CP · сообщение",
    "cp_reaction": "🤝 CP · реакция",
    "cp_thanks": "🙏 CP · thanks",
    "cp_manual": "🎁 CP · ручная выдача",
    "sp_manual": "🧪 SP · ручная выдача",
    "warn": "⚠️ Варн",
    "unwarn": "➖ Снятие варна",
    "spend": "💸 Траты/магазин",
    "admin_adjust": "⚖️ Коррекция админом",
    "exchange": "🔁 Обмен SP↔CP",
}


def _kind_value(kind: str | OperationKind | None) -> str | None:
    if kind is None:
        return None
    if isinstance(kind, OperationKind):
        return kind.value
    return str(kind)


async def count_operations(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    kind: str | OperationKind | None = None,
    since: datetime | None = None,
) -> int:
    """Сколько операций под отбор (без пагинации)."""
    stmt = select(func.count(Operation.id))
    if user_id is not None:
        stmt = stmt.where(Operation.user_id == user_id)
    kind_value = _kind_value(kind)
    if kind_value:
        stmt = stmt.where(Operation.kind == kind_value)
    if since is not None:
        stmt = stmt.where(Operation.created_at >= since)
    return int(await session.scalar(stmt) or 0)


async def list_operations(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    kind: str | OperationKind | None = None,
    since: datetime | None = None,
    limit: int = AUDIT_DEFAULT_LIMIT,
    offset: int = 0,
) -> list[Operation]:
    """Операции за отбор, новые сначала. С limit/offset — для пагинации."""
    stmt = select(Operation).order_by(
        Operation.created_at.desc(),
        Operation.id.desc(),
    )
    if user_id is not None:
        stmt = stmt.where(Operation.user_id == user_id)
    kind_value = _kind_value(kind)
    if kind_value:
        stmt = stmt.where(Operation.kind == kind_value)
    if since is not None:
        stmt = stmt.where(Operation.created_at >= since)
    stmt = stmt.offset(offset).limit(limit)
    return list((await session.scalars(stmt)).all())
