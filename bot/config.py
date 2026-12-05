"""Настройки бота. Значения читаются из .env (см. .env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

load_dotenv(ENV_FILE)

DEFAULT_DB_URL = "sqlite+aiosqlite:///data/bot.db"
_SQLITE_PREFIX = "sqlite+aiosqlite:///"


def _normalize_db_url(url: str) -> str:
    """Делает путь к SQLite-файлу абсолютным, чтобы база не зависела от cwd."""
    if not url.startswith(_SQLITE_PREFIX):
        return url

    raw_path = url[len(_SQLITE_PREFIX):]
    if raw_path == ":memory:":
        return url

    path = Path(raw_path)
    if not path.is_absolute():
        path = BASE_DIR / path
    return _SQLITE_PREFIX + path.resolve().as_posix()


def _parse_admin_ids(raw: str) -> tuple[int, ...]:
    admin_ids: list[int] = []
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            admin_ids.append(int(chunk))
        except ValueError as exc:
            raise ValueError(f"ADMIN_IDS: «{chunk}» не похоже на Telegram ID") from exc
    return tuple(admin_ids)


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым числом, получено: {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} должен быть ≥ {minimum}, получено: {value}")
    return value


def _env_optional_int(name: str) -> int | None:
    """Необязательный целочисленный ID: пустое значение — None."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым числом, получено: {raw!r}") from exc


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть числом, получено: {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} должен быть ≥ {minimum}, получено: {value}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    """Флаг из .env: on/off, 1/0, true/false, да/нет."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "on", "true", "yes", "да", "вкл"}


def _parse_time(raw: str) -> time:
    try:
        hours, minutes = raw.strip().split(":")
        return time(int(hours), int(minutes))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"REPORT_TIME должен быть в формате HH:MM, получено: {raw!r}") from exc


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    admin_ids: tuple[int, ...]
    owner_ids: tuple[int, ...]
    group_id: int | None
    science_chat_id: int | None
    db_url: str
    timezone: str
    newbie_immunity_days: int
    cp_norm_per_period: float
    sp_norm_per_period: float
    balance_threshold: float
    activity_t: float
    auto_convert: bool
    warn_lifetime_days: int
    report_interval_days: int
    report_time: time


def load_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError(
            "BOT_TOKEN не задан. Создай .env по шаблону .env.example и укажи токен от @BotFather."
        )

    return Settings(
        bot_token=bot_token,
        admin_ids=_parse_admin_ids(os.getenv("ADMIN_IDS", "")),
        owner_ids=_parse_admin_ids(os.getenv("OWNER_IDS", "")),
        group_id=_env_optional_int("GROUP_ID"),
        science_chat_id=_env_optional_int("SCIENCE_CHAT_ID"),
        db_url=_normalize_db_url(os.getenv("DB_URL", DEFAULT_DB_URL).strip()),
        timezone=os.getenv("TIMEZONE", "Europe/Moscow").strip(),
        newbie_immunity_days=_env_int("NEWBIE_IMMUNITY_DAYS", 7),
        cp_norm_per_period=_env_float("CP_NORM_PER_PERIOD", 30.0),
        sp_norm_per_period=_env_float("SP_NORM_PER_PERIOD", 10.0),
        balance_threshold=_env_float("BALANCE_THRESHOLD", 1.5, minimum=0.1),
        activity_t=_env_float("ACTIVITY_T", 25.0),
        auto_convert=_env_bool("AUTO_CONVERT", True),
        warn_lifetime_days=_env_int("WARN_LIFETIME_DAYS", 14),
        report_interval_days=_env_int("REPORT_INTERVAL_DAYS", 5),
        report_time=_parse_time(os.getenv("REPORT_TIME", "12:00")),
    )


settings = load_settings()


def is_admin_id(tg_id: int) -> bool:
    """Администратор: обычный админ или владелец с расширенными правами."""
    return tg_id in settings.admin_ids or tg_id in settings.owner_ids


def is_owner_id(tg_id: int) -> bool:
    """Владелец: может менять правила бота."""
    return tg_id in settings.owner_ids
