"""Динамические правила сообщества: владельцы меняют их без перезапуска Шарки.

Значения лежат в `bot_settings`; если ключа нет, берётся дефолт из .env/кода.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import settings
from bot.database.models import BotSetting

DEFAULT_ACTIVITY_T = settings.activity_t
DEFAULT_IMMUNITY_DAYS = settings.newbie_immunity_days
DEFAULT_COOLDOWN_SECONDS = 90
DEFAULT_MIN_MESSAGE_CHARS = 25
DEFAULT_TEXT_DAILY_CAP = 13.0
DEFAULT_SOCIAL_DAILY_CAP = 3.0
DEFAULT_REACTION_PAIR_CAP = 1.0
DEFAULT_THANKS_PAIR_MAX = 2


@dataclass(frozen=True, slots=True)
class Rules:
    activity_t: float
    immunity_days: int
    cooldown_seconds: int
    min_message_chars: int
    text_daily_cap: float
    social_daily_cap: float
    reaction_pair_cap: float
    thanks_pair_max: int


RULES_KEYS = (
    "rule_activity_t",
    "rule_immunity_days",
    "rule_cooldown_seconds",
    "rule_min_message_chars",
    "rule_text_daily_cap",
    "rule_social_daily_cap",
    "rule_reaction_pair_cap",
    "rule_thanks_pair_max",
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


async def get_rules(session: AsyncSession) -> Rules:
    """Собирает текущие правила, подставляя дефолты для отсутствующих ключей."""
    rows = (await session.execute(select(BotSetting.key, BotSetting.value))).all()
    stored = dict(rows)

    return Rules(
        activity_t=_as_float(stored.get("rule_activity_t"), DEFAULT_ACTIVITY_T),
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


def validate_rule_value(key: str, raw: str) -> str:
    """Проверяет значение правила и возвращает канонический вид."""
    raw = raw.strip()
    if not raw:
        raise ValueError("Значение не задано")

    if key == "rule_activity_t":
        value = f"{_parse_positive(raw, allow_zero=True):g}"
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
    """Удаляет все переопределения — дальше снова раШаркиют дефолты."""
    for key in RULES_KEYS:
        setting = await session.get(BotSetting, key)
        if setting is not None:
            await session.delete(setting)
