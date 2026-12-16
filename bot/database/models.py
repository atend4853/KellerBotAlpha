"""ORM-модели Шарки."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from bot.database.base import Base


def utcnow() -> datetime:
    """Текущее UTC-время без tzinfo: SQLite не хранит часовой пояс."""
    return datetime.now(UTC).replace(tzinfo=None)


class User(Base):
    """Участник сообщества и его счётчики.

    SP — Science Points (интеллектуальный вклад),
    CP — Communication Points (общение и активность).
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)

    # --- Личность ---
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str] = mapped_column(String(255), default="")

    # --- Время ---
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    # --- Science Points: история и кошелёк ---
    sp_earned: Mapped[float] = mapped_column(Float, default=0.0)
    sp_balance: Mapped[float] = mapped_column(Float, default=0.0)

    # --- Communication Points: история и кошелёк ---
    cp_earned: Mapped[float] = mapped_column(Float, default=0.0)
    cp_balance: Mapped[float] = mapped_column(Float, default=0.0)
    last_paid_message_at: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Активность за скользящие 14 дней ---
    active_score_14d: Mapped[float] = mapped_column(Float, default=0.0)

    # --- Контент ---
    articles_count: Mapped[int] = mapped_column(Integer, default=0)
    excerpts_count: Mapped[int] = mapped_column(Integer, default=0)

    # --- Статусы и защита участника ---
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_frozen: Mapped[bool] = mapped_column(Boolean, default=False)
    frozen_until: Mapped[datetime | None] = mapped_column(DateTime)
    immunity_until: Mapped[datetime | None] = mapped_column(DateTime)
    activity_grace_until: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Жизненный цикл по активности ---
    activity_warning_at: Mapped[datetime | None] = mapped_column(DateTime)
    activity_warning_deadline: Mapped[datetime | None] = mapped_column(DateTime)
    activity_candidate_at: Mapped[datetime | None] = mapped_column(DateTime)
    appeal_requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    appeal_text: Mapped[str | None] = mapped_column(Text)
    freeze_used_at: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Закон первой научной работы ---
    first_work_due_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_warning_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_deadline: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_candidate_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_done_at: Mapped[datetime | None] = mapped_column(DateTime)
    first_work_exempt_at: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Мягкий пинг тишины ---
    silence_ping_at: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Варны (отдельный ручной инструмент) ---
    warning_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    warn_count: Mapped[int] = mapped_column(Integer, default=0)
    warning_reason: Mapped[str | None] = mapped_column(Text)

    operations: Mapped[list[Operation]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="Operation.user_id",
    )

    def __repr__(self) -> str:  # pragma: no cover - удобство отладки
        return f"<User id={self.id} tg_id={self.tg_id} username={self.username!r}>"


class OperationKind(StrEnum):
    """Типы операций для журнала (/audit)."""

    SP_AWARD = "sp_award"
    CP_MESSAGE = "cp_message"
    CP_REACTION = "cp_reaction"
    CP_THANKS = "cp_thanks"
    CP_MANUAL = "cp_manual"
    SP_MANUAL = "sp_manual"
    WARN = "warn"
    UNWARN = "unwarn"
    SPEND = "spend"
    ADMIN_ADJUST = "admin_adjust"
    EXCHANGE = "exchange"


class Operation(Base):
    """Журнал начислений и списаний: основа для /audit и статистики."""

    __tablename__ = "operations"
    __table_args__ = (
        Index("ix_operations_user_created", "user_id", "created_at"),
        Index("ix_operations_source_message", "source_user_id", "chat_id", "message_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    # Кто начислил бонус (для реакций и /thanks), если это не система.
    source_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(32))
    sp_amount: Mapped[float] = mapped_column(Float, default=0.0)
    cp_amount: Mapped[float] = mapped_column(Float, default=0.0)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="operations", foreign_keys=[user_id])
    source_user: Mapped[User | None] = relationship(foreign_keys=[source_user_id])

    def __repr__(self) -> str:  # pragma: no cover - удобство отладки
        return (
            f"<Operation id={self.id} user_id={self.user_id} "
            f"kind={self.kind} sp={self.sp_amount} cp={self.cp_amount}>"
        )


class WarnRecord(Base):
    """Один варн со сроком действия и возможностью отзыва."""

    __tablename__ = "warn_records"
    __table_args__ = (
        Index("ix_warn_records_active", "user_id", "expires_at", "revoked_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    source_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
    )
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)

    # --- Апелляция на конкретный варн ---
    appeal_text: Mapped[str | None] = mapped_column(Text)
    appeal_requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    appeal_resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    appeal_resolved_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    appeal_status: Mapped[str | None] = mapped_column(String(16))


class ChatMessage(Base):
    """Последние сообщения чата: по ним находим автора при реакции."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("chat_id", "message_id", name="uq_messages_chat_message"),
        Index("ix_messages_chat_message", "chat_id", "message_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    message_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship()


class BotSetting(Base):
    """Простое key-value хранилище состояния Шарки (якорь отчётов и т.п.)."""

    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

