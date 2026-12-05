"""Единое оформление ответов бота: заголовки, поля, прогресс и подсказки."""

from __future__ import annotations

from html import escape

DIVIDER = "━━━━━━━━━━━━━━━━━━"


def title(text: str, icon: str = "") -> str:
    """Заголовок с разделителем под ним."""
    prefix = f"{icon} " if icon else ""
    return f"{prefix}<b>{escape(text)}</b>\n{DIVIDER}"


def field(icon: str, label: str, value: str) -> str:
    """Одна строка «иконка · подпись · значение». Value уже HTML-безопасен."""
    return f"{icon} {label}: <b>{value}</b>"


def num(value: float) -> str:
    """Число без лишних нулей: 15.0 → 15, 2.50 → 2.5."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def bar(value: float, limit: float, width: int = 10) -> str:
    """Компактный прогресс-бар, если лимит положительный."""
    if limit <= 0:
        return "░" * width
    filled = min(width, max(0, round(value / limit * width)))
    return "█" * filled + "░" * (width - filled)


def hint(text: str) -> str:
    """Небольшая подсказка курсивом."""
    return f"<i>💡 {escape(text)}</i>"


def user_label(full_name: str | None, username: str | None = None) -> str:
    """HTML-безопасное имя участника с опциональным @username."""
    name = escape(full_name or "Участник")
    if username:
        name += f" (@{escape(username)})"
    return name


def balance_status(ratio: float, threshold: float) -> str:
    """Короткая оценка балансовой нормы."""
    return "✅ в норме" if ratio + 1e-9 >= threshold else "⚠️ ниже нормы"
