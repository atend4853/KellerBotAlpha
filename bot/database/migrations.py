"""Простые миграции для SQLite до внедрения Alembic."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from bot.config import settings
from bot.database.models import utcnow

logger = logging.getLogger(__name__)

_OPERATIONS_NEW_COLUMNS = {
    "source_user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    "chat_id": "BIGINT",
    "message_id": "BIGINT",
}

_USERS_NEW_COLUMNS = {
    "sp_earned": "FLOAT DEFAULT 0 NOT NULL",
    "sp_balance": "FLOAT DEFAULT 0 NOT NULL",
    "cp_earned": "FLOAT DEFAULT 0 NOT NULL",
    "cp_balance": "FLOAT DEFAULT 0 NOT NULL",
    "last_paid_message_at": "DATETIME",
    "active_score_14d": "FLOAT DEFAULT 0 NOT NULL",
    "articles_count": "INTEGER DEFAULT 0 NOT NULL",
    "excerpts_count": "INTEGER DEFAULT 0 NOT NULL",
    "is_admin": "BOOLEAN DEFAULT 0 NOT NULL",
    "is_frozen": "BOOLEAN DEFAULT 0 NOT NULL",
    "frozen_until": "DATETIME",
    "immunity_until": "DATETIME",
    "activity_grace_until": "DATETIME",
    "activity_warning_at": "DATETIME",
    "activity_warning_deadline": "DATETIME",
    "activity_candidate_at": "DATETIME",
    "appeal_requested_at": "DATETIME",
    "appeal_text": "TEXT",
    "freeze_used_at": "DATETIME",
    "warning_started_at": "DATETIME",
    "warn_count": "INTEGER DEFAULT 0 NOT NULL",
    "warning_reason": "TEXT",
    "first_work_due_at": "DATETIME",
    "first_work_reminded_at": "DATETIME",
    "first_work_warning_at": "DATETIME",
    "first_work_deadline": "DATETIME",
    "first_work_candidate_at": "DATETIME",
    "first_work_done_at": "DATETIME",
    "first_work_exempt_at": "DATETIME",
    "silence_ping_at": "DATETIME",
}

_WARN_RECORDS_NEW_COLUMNS = {
    "appeal_text": "TEXT",
    "appeal_requested_at": "DATETIME",
    "appeal_resolved_at": "DATETIME",
    "appeal_resolved_by_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    "appeal_status": "VARCHAR(16)",
}

_LEGACY_TABLES = ("reviews", "works")

_INDEXES = (
    (
        "CREATE INDEX IF NOT EXISTS ix_operations_source_user_id "
        "ON operations (source_user_id)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS ix_operations_source_message "
        "ON operations (source_user_id, chat_id, message_id)"
    ),
)

_WARN_LIFETIME_DAYS = settings.warn_lifetime_days

# Правила и служебные ключи, которые больше не используются.
_OBSOLETE_SETTINGS = (
    "rule_cp_norm",
    "rule_sp_norm",
    "rule_balance_threshold",
    "rule_auto_convert",
    "rule_norm_days",
    "rule_strict_norms",
    "rule_report_interval_days",
    "rule_report_time",
    "report_anchor_date",
    "report_last_date",
    "autoconvert_last_period",
)


def _as_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _backfill_warn_records(conn: Connection) -> None:
    """Переносит старый счётчик варнов в записи со сроком действия."""
    rows = conn.execute(
        text(
            "SELECT u.id, u.warn_count, u.warning_started_at, u.first_seen_at "
            "FROM users u "
            "WHERE u.warn_count > 0 "
            "AND NOT EXISTS (SELECT 1 FROM warn_records w WHERE w.user_id = u.id)"
        )
    ).mappings().all()

    now = utcnow()
    for row in rows:
        count = int(row["warn_count"] or 0)
        created = (
            _as_datetime(row["warning_started_at"])
            or _as_datetime(row["first_seen_at"])
            or now
        )
        expires = created + timedelta(days=_WARN_LIFETIME_DAYS)
        active = count if expires > now else 0

        for _ in range(count):
            conn.execute(
                text(
                    "INSERT INTO warn_records "
                    "(user_id, source_user_id, reason, created_at, expires_at, revoked_at) "
                    "VALUES (:user_id, NULL, :reason, :created_at, :expires_at, NULL)"
                ),
                {
                    "user_id": row["id"],
                    "reason": "Перенесён из старого счётчика",
                    "created_at": created,
                    "expires_at": expires,
                },
            )

        if active != count:
            conn.execute(
                text(
                    "UPDATE users "
                    "SET warn_count = :active, warning_started_at = NULL, warning_reason = NULL "
                    "WHERE id = :id"
                ),
                {"active": active, "id": row["id"]},
            )


def _extend_active_warn_lifetime(conn: Connection) -> None:
    """Продлевает активные варны до нового срока (было 7 дней, стало 14).

    Условие идемпотентно: после первого прогона expires_at уже равен
    created_at + срок, и повторный UPDATE ничего не меняет.
    """
    conn.execute(
        text(
            "UPDATE warn_records SET expires_at = datetime(created_at, :delta) "
            "WHERE revoked_at IS NULL "
            "AND expires_at < datetime(created_at, :delta)"
        ),
        {"delta": f"+{_WARN_LIFETIME_DAYS} days"},
    )


def _reset_expired_freezes(conn: Connection) -> None:
    """Снимает флаг заморозки, срок которой уже прошёл."""
    conn.execute(
        text(
            "UPDATE users SET is_frozen = 0, frozen_until = NULL "
            "WHERE is_frozen = 1 AND frozen_until IS NOT NULL AND frozen_until <= :now"
        ),
        {"now": utcnow().isoformat(sep=" ")},
    )


def _backfill_first_work(conn: Connection) -> None:
    """Существующих пользователей помечает как прошедших закон первой работы.

    Новый закон действует только для новых входов: у старых ставится
    first_work_exempt_at, а если у человека уже >= 3 SP — закрываем.
    """
    conn.execute(
        text(
            "UPDATE users SET "
            "first_work_done_at = :now "
            "WHERE first_work_done_at IS NULL AND first_work_exempt_at IS NULL "
            "AND CAST(sp_earned AS REAL) >= 3"
        ),
        {"now": utcnow().isoformat(sep=" ")},
    )
    conn.execute(
        text(
            "UPDATE users SET first_work_exempt_at = :now "
            "WHERE first_work_exempt_at IS NULL AND first_work_done_at IS NULL"
        ),
        {"now": utcnow().isoformat(sep=" ")},
    )


def _cleanup_orphans(conn: Connection, tables: set[str]) -> None:
    """Удаляет записи, ссылающиеся на уже удалённых пользователей."""
    if "operations" in tables:
        conn.execute(
            text("DELETE FROM operations WHERE user_id NOT IN (SELECT id FROM users)")
        )
        conn.execute(
            text(
                "UPDATE operations SET source_user_id = NULL "
                "WHERE source_user_id IS NOT NULL "
                "AND source_user_id NOT IN (SELECT id FROM users)"
            )
        )
    if "messages" in tables:
        conn.execute(
            text("DELETE FROM messages WHERE user_id NOT IN (SELECT id FROM users)")
        )
    if "warn_records" in tables:
        conn.execute(
            text("DELETE FROM warn_records WHERE user_id NOT IN (SELECT id FROM users)")
        )
        conn.execute(
            text(
                "UPDATE warn_records SET source_user_id = NULL "
                "WHERE source_user_id IS NOT NULL "
                "AND source_user_id NOT IN (SELECT id FROM users)"
            )
        )


def _drop_empty_legacy_tables(conn: Connection, tables: set[str]) -> None:
    """Удаляет устаревшие пустые таблицы старой модели рецензирования."""
    for table in _LEGACY_TABLES:
        if table not in tables:
            continue
        count = int(conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())
        if count == 0:
            conn.execute(text(f"DROP TABLE IF EXISTS {table}"))
            logger.info("Удалена пустая устаревшая таблица %s", table)
        else:
            logger.warning(
                "Устаревшая таблица %s не пуста — оставляю без изменений", table
            )


def _drop_obsolete_settings(conn: Connection, tables: set[str]) -> None:
    """Удаляет настройки снятых подсистем (периодная норма, обмен, отчёты)."""
    if "bot_settings" not in tables:
        return
    for key in _OBSOLETE_SETTINGS:
        conn.execute(
            text("DELETE FROM bot_settings WHERE key = :key"),
            {"key": key},
        )


def apply_migrations(conn: Connection) -> None:
    """Идемпотентно догоняет схему старой базы до текущих моделей."""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())

    if "operations" in tables:
        existing = {column["name"] for column in inspector.get_columns("operations")}
        for name, ddl in _OPERATIONS_NEW_COLUMNS.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE operations ADD COLUMN {name} {ddl}"))
        for statement in _INDEXES:
            conn.execute(text(statement))

    if "users" in tables:
        existing = {column["name"] for column in inspector.get_columns("users")}
        for name, ddl in _USERS_NEW_COLUMNS.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))

        # Старым пользователям тоже даём защиту новичка от момента регистрации.
        conn.execute(
            text(
                "UPDATE users "
                "SET immunity_until = datetime(first_seen_at, :delta) "
                "WHERE immunity_until IS NULL"
            ),
            {"delta": f"+{settings.newbie_immunity_days} days"},
        )
        # Иммунитет был 7 дней; доводим его до актуального срока (14 дней).
        conn.execute(
            text(
                "UPDATE users "
                "SET immunity_until = datetime(first_seen_at, :delta) "
                "WHERE immunity_until IS NOT NULL "
                "AND immunity_until < datetime(first_seen_at, :delta)"
            ),
            {"delta": f"+{settings.newbie_immunity_days} days"},
        )
        # Раньше был только флаг предупреждения — превращаем его в один варн.
        conn.execute(
            text(
                "UPDATE users SET warn_count = 1 "
                "WHERE warning_started_at IS NOT NULL AND warn_count = 0"
            )
        )
        _reset_expired_freezes(conn)
        _backfill_first_work(conn)

    if "warn_records" in tables:
        existing = {column["name"] for column in inspector.get_columns("warn_records")}
        for name, ddl in _WARN_RECORDS_NEW_COLUMNS.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE warn_records ADD COLUMN {name} {ddl}"))
        _backfill_warn_records(conn)
        _extend_active_warn_lifetime(conn)

    _cleanup_orphans(conn, tables)
    _drop_empty_legacy_tables(conn, tables)
    _drop_obsolete_settings(conn, tables)
