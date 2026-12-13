"""Единое оформление ответов Шарки: заголовки, поля, прогресс и подсказки."""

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


def ratio_parts(cp: float, sp: float) -> tuple[str, float, float, str]:
    """Зона визуального индикатора SP/CP.

    Возвращает (иконка, доля SP в %, доля CP в %, подпись зоны).
    Считается по зараШаркинным баллам за всё время.
    """
    cp = max(float(cp), 0.0)
    sp = max(float(sp), 0.0)
    total = cp + sp
    if total <= 0:
        return "⚪", 50.0, 50.0, "нет данных"

    sp_share = sp / total * 100.0
    cp_share = 100.0 - sp_share
    if 40.0 <= sp_share <= 60.0:
        return "🟢", sp_share, cp_share, "сбалансированный вклад"
    if 20.0 <= sp_share < 40.0 or 60.0 < sp_share <= 80.0:
        return "🟡", sp_share, cp_share, "рабочий диапазон"
    return "🔴", sp_share, cp_share, "выраженный перекос"


def ratio_indicator(cp: float, sp: float) -> str:
    """Готовая строка индикатора SP/CP для профиля и отчётов."""
    icon, sp_share, cp_share, label = ratio_parts(cp, sp)
    if label == "нет данных":
        return f"{icon} SP/CP: нет данных"
    return f"{icon} {label} · SP {sp_share:.0f}% / CP {cp_share:.0f}%"
