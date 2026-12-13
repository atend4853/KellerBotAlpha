"""Резервное копирование SQLite-базы прямо во время раШарки Шарки."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from bot.config import BASE_DIR, settings
from bot.database.models import utcnow

_SQLITE_PREFIX = "sqlite+aiosqlite:///"
BACKUP_KEEP = 10
MAX_BACKUP_BYTES = 49 * 1024 * 1024


def database_path() -> Path | None:
    """Возвращает путь к файлу SQLite или None, если база не файловая."""
    if not settings.db_url.startswith(_SQLITE_PREFIX):
        return None
    raw_path = settings.db_url[len(_SQLITE_PREFIX):]
    if not raw_path or raw_path == ":memory:":
        return None
    path = Path(raw_path)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path.resolve()


def _backup_sync(source: Path, target: Path) -> None:
    """Копирует базу через SQLite Backup API и проверяет целостность копии."""
    target.parent.mkdir(parents=True, exist_ok=True)
    source_conn = sqlite3.connect(str(source))
    target_conn = sqlite3.connect(str(target))
    try:
        source_conn.backup(target_conn)
        check = target_conn.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            detail = check[0] if check else "нет ответа"
            raise RuntimeError(f"Проверка копии не прошла: {detail}")
    finally:
        target_conn.close()
        source_conn.close()


def _rotate_backups(backup_dir: Path, keep: int = BACKUP_KEEP) -> None:
    """Оставляет только последние N копий, чтобы диск не заполнялся."""
    backups = sorted(
        backup_dir.glob("bot-backup-*.db"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for old in backups[keep:]:
        try:
            old.unlink()
        except OSError:
            continue


def _new_target(backup_dir: Path) -> Path:
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"bot-backup-{stamp}.db"
    counter = 1
    while target.exists():
        target = backup_dir / f"bot-backup-{stamp}-{counter}.db"
        counter += 1
    return target


async def create_backup() -> Path:
    """Создаёт согласованную копию базы и возвращает путь к файлу."""
    source = database_path()
    if source is None:
        raise RuntimeError("Резервное копирование поддерживается только для SQLite.")
    if not source.exists():
        raise FileNotFoundError("Файл базы данных не найден.")

    backup_dir = source.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = _new_target(backup_dir)

    try:
        await asyncio.to_thread(_backup_sync, source, target)
    except Exception:
        target.unlink(missing_ok=True)
        raise

    _rotate_backups(backup_dir)
    return target
