"""Active_Score_14d и порог низкой активности.

Считаем только базовые текстовые сообщения и принятые SP, чтобы метрика не
зависела от взаимных лайков и ручных выдач.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import is_admin_id, settings
from bot.database.models import Operation, OperationKind, User, utcnow
from bot.services.rules import Rules, get_rules
from bot.services.timeutils import to_local

ACTIVE_DAYS = 14
TEXT_DAY_CAP = 5.0
LOW_ACTIVITY_N = 20
LOW_T_MIN = 5.0
LOW_T_MAX = 10.0
_COUNTED_KINDS = (OperationKind.CP_MESSAGE, OperationKind.SP_AWARD)


def _window_start(now: datetime) -> datetime:
    """Начало 14-дневного окна в локальных сутях, переведённое в naive UTC."""
    tz = ZoneInfo(settings.timezone)
    local_today = now.replace(tzinfo=UTC).astimezone(tz).date()
    first_day = local_today - timedelta(days=ACTIVE_DAYS - 1)
    local_start = datetime.combine(first_day, time.min, tzinfo=tz)
    return local_start.astimezone(UTC).replace(tzinfo=None)


async def _score_map(
    session: AsyncSession,
    now: datetime,
    *,
    user_id: int | None = None,
) -> dict[int, float]:
    stmt = select(
        Operation.user_id,
        Operation.kind,
        Operation.cp_amount,
        Operation.sp_amount,
        Operation.created_at,
    ).where(
        Operation.kind.in_(_COUNTED_KINDS),
        Operation.created_at >= _window_start(now),
        Operation.created_at <= now,
    )
    if user_id is not None:
        stmt = stmt.where(Operation.user_id == user_id)

    per_day: dict[int, dict[date, list[float]]] = defaultdict(
        lambda: defaultdict(lambda: [0.0, 0.0])
    )
    for row in (await session.execute(stmt)).all():
        day = to_local(row.created_at, settings.timezone).date()
        bucket = per_day[row.user_id][day]
        if row.kind == OperationKind.CP_MESSAGE:
            bucket[0] += float(row.cp_amount or 0.0)
        else:
            bucket[1] += float(row.sp_amount or 0.0)

    return {
        uid: round(
            sum(min(cp, TEXT_DAY_CAP) + sp for cp, sp in days.values()),
            2,
        )
        for uid, days in per_day.items()
    }


def _eligible_filter(now: datetime):
    return (
        or_(User.immunity_until.is_(None), User.immunity_until <= now),
        or_(
            User.is_frozen.is_(False),
            and_(
                User.is_frozen.is_(True),
                User.frozen_until.is_not(None),
                User.frozen_until <= now,
            ),
        ),
    )


async def score_map(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[int, float]:
    """Active_Score_14d всех участников одним проходом по операциям."""
    return await _score_map(session, now or utcnow())


async def recompute_active_score(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> float:
    """Обновляет и возвращает Active_Score_14d для участника."""
    now = now or utcnow()
    scores = await _score_map(session, now, user_id=user.id)
    user.active_score_14d = scores.get(user.id, 0.0)
    await session.flush()
    return user.active_score_14d


async def activity_threshold(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    rules: Rules | None = None,
) -> tuple[int, float]:
    """Возвращает (N участников без защиты, порог T).

    Если в правилах задан `activity_t > 0`, используется он. Значение 0
    включает старую авто-эвристику по медиане.
    """
    now = now or utcnow()
    rules = rules or await get_rules(session)
    immune_ok, frozen_ok = _eligible_filter(now)
    ids = set(
        (
            await session.scalars(select(User.id).where(immune_ok, frozen_ok))
        ).all()
    )
    count = len(ids)
    if rules.activity_t > 0:
        return count, round(float(rules.activity_t), 2)
    if count < LOW_ACTIVITY_N:
        return count, LOW_T_MIN

    scores = await _score_map(session, now)
    values = [scores.get(user_id, 0.0) for user_id in ids]
    med = float(median(values)) if values else 0.0
    threshold = max(LOW_T_MIN, min(LOW_T_MAX, med - 5.0))
    return count, round(threshold, 2)


async def low_activity_candidates(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> tuple[float, list[tuple[User, float]]]:
    """Участники с Active_Score_14d ниже порога T; авто-действий нет."""
    now = now or utcnow()
    _, threshold = await activity_threshold(session, now=now)
    immune_ok, frozen_ok = _eligible_filter(now)
    users = (
        await session.scalars(select(User).where(immune_ok, frozen_ok).order_by(User.id))
    ).all()

    candidates: list[tuple[User, float]] = []
    for user in users:
        if is_admin_id(user.tg_id):
            continue
        score = await recompute_active_score(session, user, now=now)
        if score < threshold:
            candidates.append((user, score))

    candidates.sort(key=lambda item: (item[1], item[0].id))
    await session.commit()
    return threshold, candidates
