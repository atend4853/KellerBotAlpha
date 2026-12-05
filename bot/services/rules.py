"""Динамические правила сообщества: владельцы меняют их без перезапуска бота.

Значения лежат в `bot_settings`; если ключа нет, берётся дефолт из .env/кода.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import BotSetting

DEFAULT_CP_NORM = settings.cp_norm_per_period
DEFAULT_SP_NORM = settings.sp_norm_per_period
DEFAULT_BALANCE_THRESHOLD = settings.balance_threshold
DEFAULT_ACTIVITY_T = settings.activity_t
DEFAULT_AUTO_CONVERT = settings.auto_convert
DEFAULT_NORM_DAYS = settings.report_interval_days
DEFAULT_IMMUNITY_DAYS = settings.newbie_immunity_days
DEFAULT_COOLDOWN_SECONDS = 90
DEFAULT_MIN_MESSAGE_CHARS = 25
DEFAULT_TEXT_DAILY_CAP = 13.0
DEFAULT_SOCIAL_DAILY_CAP = 3.0
DEFAULT_REACTION_PAIR_CAP = 1.0
DEFAULT_THANKS_PAIR_MAX = 2
DEFAULT_REPORT_INTERVAL_DAYS = settings.report_interval_days
DEFAULT_REPORT_TIME = settings.report_time


@dataclass(frozen=True, slots=True)
class Rules:
    cp_norm: float
    sp_norm: float
    balance_threshold: float
    activity_t: float
    auto_convert: bool
    norm_days: int
    strict_norms: bool
    immunity_days: int
    cooldown_seconds: int
    min_message_chars: int
    text_daily_cap: float
    social_daily_cap: float
    reaction_pair_cap: float
    thanks_pair_max: int
    report_interval_days: int
    report_time: time


RULES_KEYS = (
    "rule_cp_norm",
    "rule_sp_norm",
    "rule_balance_threshold",
    "rule_activity_t",
    "rule_auto_convert",
    "rule_norm_days",
    "rule_strict_norms",
    "rule_immunity_days",
    "rule_cooldown_seconds",
    "rule_min_message_chars",
    "rule_text_daily_cap",
    "rule_social_daily_cap",
    "rule_reaction_pair_cap",
    "rule_thanks_pair_max",
    "rule_report_interval_days",
    "rule_report_time",
)


def _as_float(raw: str | None, default: float) -> float:
    try:
        value = float(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _as_int(raw: str | None, default: int, *, minimum: int = 0) -> int:
    try:
        value = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def _as_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "on", "true", "yes", "да", "вкл"}


def _as_time(raw: str | None, default: time) -> time:
    if raw is None:
        return default
    try:
        hours, minutes = raw.split(":")
        return time(int(hours), int(minutes))
    except (ValueError, AttributeError):
        return default


async def get_rules(session: AsyncSession) -> Rules:
    """Собирает текущие правила, подставляя дефолты для отсутствующих ключей."""
    rows = (await session.execute(select(BotSetting.key, BotSetting.value))).all()
    stored = dict(rows)

    return Rules(
        cp_norm=_as_float(stored.get("rule_cp_norm"), DEFAULT_CP_NORM),
        sp_norm=_as_float(stored.get("rule_sp_norm"), DEFAULT_SP_NORM),
        balance_threshold=_as_float(
            stored.get("rule_balance_threshold"), DEFAULT_BALANCE_THRESHOLD
        ),
        activity_t=_as_float(stored.get("rule_activity_t"), DEFAULT_ACTIVITY_T),
        auto_convert=_as_bool(
            stored.get("rule_auto_convert"), DEFAULT_AUTO_CONVERT
        ),
        norm_days=_as_int(stored.get("rule_norm_days"), DEFAULT_NORM_DAYS, minimum=1),
        strict_norms=_as_bool(stored.get("rule_strict_norms"), True),
        immunity_days=_as_int(
            stored.get("rule_immunity_days"), DEFAULT_IMMUNITY_DAYS, minimum=0
        ),
        cooldown_seconds=_as_int(
            stored.get("rule_cooldown_seconds"), DEFAULT_COOLDOWN_SECONDS, minimum=0
        ),
        min_message_chars=_as_int(
            stored.get("rule_min_message_chars"), DEFAULT_MIN_MESSAGE_CHARS, minimum=1
        ),
        text_daily_cap=_as_float(
            stored.get("rule_text_daily_cap"), DEFAULT_TEXT_DAILY_CAP
        ),
        social_daily_cap=_as_float(
            stored.get("rule_social_daily_cap"), DEFAULT_SOCIAL_DAILY_CAP
        ),
        reaction_pair_cap=_as_float(
            stored.get("rule_reaction_pair_cap"), DEFAULT_REACTION_PAIR_CAP
        ),
        thanks_pair_max=_as_int(
            stored.get("rule_thanks_pair_max"), DEFAULT_THANKS_PAIR_MAX, minimum=1
        ),
        report_interval_days=_as_int(
            stored.get("rule_report_interval_days"),
            DEFAULT_REPORT_INTERVAL_DAYS,
            minimum=1,
        ),
        report_time=_as_time(stored.get("rule_report_time"), DEFAULT_REPORT_TIME),
    )


def _parse_positive(raw: str, *, allow_zero: bool = False) -> float:
    try:
        value = float(raw.replace(",", "."))
    except ValueError as exc:
        raise ValueError("Нужно число, например 25 или 2.5") from exc
    if not math.isfinite(value):
        raise ValueError("Нужно обычное число, не nan и не бесконечность")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError("Число должно быть положительным")
    return value


def _parse_int(raw: str, *, minimum: int = 0) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("Нужно целое число") from exc
    if value < minimum:
        raise ValueError(f"Число должно быть ≥ {minimum}")
    return value


def _parse_time(raw: str) -> str:
    try:
        hours, minutes = raw.split(":")
        parsed = time(int(hours), int(minutes))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Время в формате ЧЧ:ММ, например 12:30") from exc
    return parsed.strftime("%H:%M")


def _parse_switch(raw: str) -> str:
    if raw.lower() not in {"on", "off", "вкл", "выкл", "1", "0"}:
        raise ValueError("Укажи on или off")
    return "1" if raw.lower() in {"on", "вкл", "1"} else "0"


def validate_rule_value(key: str, raw: str) -> str:
    """Проверяет значение правила и возвращает канонический вид."""
    raw = raw.strip()
    if not raw:
        raise ValueError("Значение не задано")

    if key == "rule_cp_norm":
        value = f"{_parse_positive(raw):g}"
    elif key == "rule_sp_norm":
        value = f"{_parse_positive(raw):g}"
    elif key == "rule_balance_threshold":
        value = f"{_parse_positive(raw):g}"
    elif key == "rule_activity_t":
        value = f"{_parse_positive(raw, allow_zero=True):g}"
    elif key == "rule_auto_convert":
        value = _parse_switch(raw)
    elif key == "rule_norm_days":
        value = str(_parse_int(raw, minimum=1))
    elif key == "rule_strict_norms":
        value = _parse_switch(raw)
    elif key == "rule_immunity_days":
        value = str(_parse_int(raw, minimum=0))
    elif key == "rule_cooldown_seconds":
        value = str(_parse_int(raw, minimum=0))
    elif key == "rule_min_message_chars":
        value = str(_parse_int(raw, minimum=1))
    elif key == "rule_text_daily_cap":
        value = f"{_parse_positive(raw):g}"
    elif key == "rule_social_daily_cap":
        value = f"{_parse_positive(raw, allow_zero=True):g}"
    elif key == "rule_reaction_pair_cap":
        value = f"{_parse_positive(raw, allow_zero=True):g}"
    elif key == "rule_thanks_pair_max":
        value = str(_parse_int(raw, minimum=1))
    elif key == "rule_report_interval_days":
        value = str(_parse_int(raw, minimum=1))
    elif key == "rule_report_time":
        value = _parse_time(raw)
    else:
        raise ValueError(f"Неизвестное правило: {key}")

    return value


async def update_rule(session: AsyncSession, key: str, raw: str) -> str:
    """Проверяет и сохраняет правило. Возвращает каноническое значение."""
    value = validate_rule_value(key, raw)
    setting = await session.get(BotSetting, key)
    if setting is None:
        session.add(BotSetting(key=key, value=value))
    else:
        setting.value = value
    return value


async def reset_rules(session: AsyncSession) -> None:
    """Удаляет все переопределения — дальше снова работают дефолты."""
    for key in RULES_KEYS:
        setting = await session.get(BotSetting, key)
        if setting is not None:
            await session.delete(setting)
