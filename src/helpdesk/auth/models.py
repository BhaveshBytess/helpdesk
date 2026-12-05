"""Persistent account and opaque-session entities.

These declarations use the application's shared ``Base`` so schema creation
and Alembic see the authentication tables alongside the existing entities.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..models.base import Base, UTCDateTime, utc_now

# Compatibility alias for the child integration seam; authentication tables
# now intentionally share the application's metadata.
AuthBase = Base


class UserAccount(Base):
    """A human account with a normalized login email and a persisted role."""

    __tablename__ = "user_accounts"
    __table_args__ = (
        UniqueConstraint("email", name="uq_user_accounts_email"),
        Index("ix_user_accounts_role_active", "role", "is_active"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    updated_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )
    sessions: Mapped[list["AuthSession"]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class AuthSession(Base):
    """A revocable session whose raw bearer token is never persisted."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        Index("ix_auth_sessions_account_expires", "account_id", "expires_at"),
        Index("ix_auth_sessions_expires_revoked", "expires_at", "revoked_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    account: Mapped[UserAccount] = relationship(back_populates="sessions")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    expires_at: Mapped[Any] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[Any | None] = mapped_column(UTCDateTime(), nullable=True)


# Friendly domain aliases for integrations that prefer shorter names.
User = UserAccount
UserSession = AuthSession
