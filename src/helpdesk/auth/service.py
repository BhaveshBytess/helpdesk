"""Account lifecycle, authentication, sessions, and capability checks."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from enum import StrEnum
from typing import Final

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .. import db
from ..models.base import utc_now
from .models import AuthSession, UserAccount
from .passwords import PasswordHasher, PasswordHashError

DEFAULT_SESSION_LIFETIME: Final = timedelta(hours=8)
MIN_DISPLAY_NAME_LENGTH = 1
MAX_DISPLAY_NAME_LENGTH = 200


class Role(StrEnum):
    """Canonical roles; aliases are accepted by ``coerce_role`` for migration."""

    ADMIN = "admin"
    ADMINISTRATOR = "admin"
    AGENT = "agent"
    VIEWER = "viewer"
    MEMBER = "viewer"


class Capability(StrEnum):
    VIEW_INBOX = "view_inbox"
    EDIT_TICKETS = "edit_tickets"
    SEND_REPLIES = "send_replies"
    VIEW_REPORTS = "view_reports"
    MANAGE_ROUTING = "manage_routing"
    MANAGE_USERS = "manage_users"


ROLE_CAPABILITIES: Final[dict[str, frozenset[Capability]]] = {
    Role.ADMIN.value: frozenset(Capability),
    Role.AGENT.value: frozenset(
        {
            Capability.VIEW_INBOX,
            Capability.EDIT_TICKETS,
            Capability.SEND_REPLIES,
            Capability.VIEW_REPORTS,
        }
    ),
    Role.VIEWER.value: frozenset({Capability.VIEW_INBOX, Capability.VIEW_REPORTS}),
}
_ROLE_ALIASES: Final[dict[str, str]] = {
    "administrator": Role.ADMIN.value,
    "member": Role.VIEWER.value,
    "operator": Role.AGENT.value,
}


class AccountError(ValueError):
    """Base account-domain error."""


class AccountValidationError(AccountError):
    """Raised for invalid account input."""


class AccountExistsError(AccountError):
    """Raised when an email is already registered."""


class AuthenticationError(AccountError):
    """Raised for generic authentication failure."""


class LastAdministratorError(AccountError):
    """Raised when an operation would remove the last active administrator."""


def coerce_role(role: Role | str) -> str:
    value = role.value if isinstance(role, Role) else str(role).strip().lower()
    value = _ROLE_ALIASES.get(value, value)
    if value not in ROLE_CAPABILITIES:
        raise AccountValidationError("unknown role")
    return value


def has_capability(account: UserAccount, capability: Capability | str) -> bool:
    try:
        requested = (
            capability
            if isinstance(capability, Capability)
            else Capability(str(capability))
        )
    except ValueError:
        return False
    role = _ROLE_ALIASES.get(account.role, account.role)
    return account.is_active and requested in ROLE_CAPABILITIES.get(role, frozenset())


class AccountService:
    """Transactional account and session operations."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        hasher: PasswordHasher | None = None,
        session_lifetime: timedelta = DEFAULT_SESSION_LIFETIME,
    ) -> None:
        self.session_factory = session_factory
        self.hasher = hasher or PasswordHasher()
        self.session_lifetime = session_lifetime
        self._dummy_hash: str | None = None

    def create_account(
        self,
        email: str,
        password: str,
        *,
        role: Role | str = Role.VIEWER,
        display_name: str | None = None,
    ) -> UserAccount:
        normalized_email = _normalize_email(email)
        normalized_name = _normalize_display_name(
            display_name if display_name is not None else normalized_email
        )
        canonical_role = coerce_role(role)
        try:
            password_hash = self.hasher.hash(password)
        except PasswordHashError as exc:
            raise AccountValidationError(str(exc)) from exc
        with db.session_scope(self.session_factory) as session:
            if session.scalar(
                select(UserAccount).where(UserAccount.email == normalized_email)
            ):
                raise AccountExistsError("an account with this email already exists")
            account = UserAccount(
                email=normalized_email,
                display_name=normalized_name,
                password_hash=password_hash,
                role=canonical_role,
                is_active=True,
            )
            session.add(account)
            session.flush()
            return account

    def authenticate(self, email: str, password: str) -> UserAccount | None:
        try:
            normalized_email = _normalize_email(email)
        except AccountValidationError:
            normalized_email = ""
        with self.session_factory() as session:
            account = session.scalar(
                select(UserAccount).where(UserAccount.email == normalized_email)
            )
            if self._dummy_hash is None:
                self._dummy_hash = self.hasher.hash(secrets.token_urlsafe(32))
            encoded = account.password_hash if account else self._dummy_hash
            valid = self.hasher.verify(password, encoded)
            if account is None or not account.is_active or not valid:
                return None
            session.expunge(account)
            return account

    def require_authentication(self, email: str, password: str) -> UserAccount:
        account = self.authenticate(email, password)
        if account is None:
            raise AuthenticationError("invalid email or password")
        return account

    def create_session(
        self,
        account: UserAccount,
        *,
        lifetime: timedelta | None = None,
    ) -> tuple[str, AuthSession]:
        if not account.is_active:
            raise AuthenticationError("account is disabled")
        raw_token = secrets.token_urlsafe(32)
        now = utc_now()
        auth_session = AuthSession(
            account_id=account.id,
            token_hash=_token_hash(raw_token),
            created_at=now,
            expires_at=now + (lifetime or self.session_lifetime),
        )
        with db.session_scope(self.session_factory) as session:
            session.add(auth_session)
            session.flush()
            return raw_token, auth_session

    def resolve_session(self, raw_token: str | None) -> UserAccount | None:
        if not raw_token or len(raw_token) > 256:
            return None
        now = utc_now()
        with self.session_factory() as session:
            auth_session = session.scalar(
                select(AuthSession).where(
                    AuthSession.token_hash == _token_hash(raw_token),
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > now,
                )
            )
            if auth_session is None:
                return None
            account = session.get(UserAccount, auth_session.account_id)
            if account is None or not account.is_active:
                return None
            session.expunge(account)
            return account

    def revoke_session(self, raw_token: str | None) -> bool:
        if not raw_token or len(raw_token) > 256:
            return False
        with db.session_scope(self.session_factory) as session:
            result = session.execute(
                update(AuthSession)
                .where(
                    AuthSession.token_hash == _token_hash(raw_token),
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=utc_now())
            )
            return bool(result.rowcount)

    def revoke_all_sessions(self, account_id: int) -> int:
        with db.session_scope(self.session_factory) as session:
            result = session.execute(
                update(AuthSession)
                .where(
                    AuthSession.account_id == account_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=utc_now())
            )
            return int(result.rowcount or 0)

    def set_role(self, account_id: int, role: Role | str) -> UserAccount:
        canonical_role = coerce_role(role)
        with db.session_scope(self.session_factory) as session:
            account = _get_account(session, account_id)
            if (
                account.is_active
                and _is_admin(account.role)
                and canonical_role != Role.ADMIN.value
                and _active_admin_count(session) <= 1
            ):
                raise LastAdministratorError(
                    "the last active administrator cannot be demoted"
                )
            account.role = canonical_role
            session.flush()
            return account

    def deactivate_account(self, account_id: int) -> UserAccount:
        with db.session_scope(self.session_factory) as session:
            account = _get_account(session, account_id)
            if (
                account.is_active
                and _is_admin(account.role)
                and _active_admin_count(session) <= 1
            ):
                raise LastAdministratorError(
                    "the last active administrator cannot be disabled"
                )
            account.is_active = False
            session.execute(
                update(AuthSession)
                .where(
                    AuthSession.account_id == account.id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=utc_now())
            )
            session.flush()
            return account

    def activate_account(self, account_id: int) -> UserAccount:
        with db.session_scope(self.session_factory) as session:
            account = _get_account(session, account_id)
            account.is_active = True
            session.flush()
            return account

    def delete_account(self, account_id: int) -> None:
        with db.session_scope(self.session_factory) as session:
            account = _get_account(session, account_id)
            if (
                account.is_active
                and _is_admin(account.role)
                and _active_admin_count(session) <= 1
            ):
                raise LastAdministratorError(
                    "the last active administrator cannot be deleted"
                )
            session.delete(account)


def _get_account(session: Session, account_id: int) -> UserAccount:
    account = session.get(UserAccount, account_id)
    if account is None:
        raise AccountValidationError("account not found")
    return account


def _active_admin_count(session: Session) -> int:
    return int(
        session.scalar(
            select(func.count(UserAccount.id)).where(
                UserAccount.role.in_((Role.ADMIN.value, "administrator")),
                UserAccount.is_active.is_(True),
            )
        )
        or 0
    )


def _is_admin(role: str) -> bool:
    return _ROLE_ALIASES.get(role, role) == Role.ADMIN.value


def _normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise AccountValidationError("email must be text")
    value = email.strip().casefold()
    if (
        not value
        or len(value) > 320
        or value.count("@") != 1
        or any(character.isspace() for character in value)
    ):
        raise AccountValidationError("email is invalid")
    return value


def _normalize_display_name(name: str) -> str:
    value = name.strip()
    if not MIN_DISPLAY_NAME_LENGTH <= len(value) <= MAX_DISPLAY_NAME_LENGTH:
        raise AccountValidationError("display name is invalid")
    return value


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
