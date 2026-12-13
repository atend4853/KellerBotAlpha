"""Подключение к базе данных, фабрика сессий и создание таблиц."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from bot.config import settings

_SQLITE_PREFIX = "sqlite+aiosqlite:///"


class Base(DeclarativeBase):
    """Базовый класс всех ORM-моделей."""


def _ensure_sqlite_dir(url: str) -> None:
    """Создаёт папку для файла SQLite, если её ещё нет."""
    if not url.startswith(_SQLITE_PREFIX):
        return

    raw_path = url[len(_SQLITE_PREFIX):]
    if raw_path == ":memory:":
        return

    Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(settings.db_url)

engine = create_async_engine(settings.db_url, echo=False)
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


if settings.db_url.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        """SQLite по умолчанию не проверяет FOREIGN KEY — включаем для каждого соединения."""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


async def init_db() -> None:
    """Создаёт таблицы и догоняет схему старых баз.

    Когда миграций станет много, стоит перейти на Alembic.
    """
    from bot.database import models  # noqa: F401  # регистрирует модели в Base.metadata
    from bot.database.migrations import apply_migrations

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(apply_migrations)


async def close_db() -> None:
    """Закрывает пул соединений при остановке Шарки."""
    await engine.dispose()
