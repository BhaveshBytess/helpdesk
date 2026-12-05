"""Authentication and role-based access control seams for the helpdesk app."""

from .service import (
    AccountExistsError,
    AccountService,
    AccountValidationError,
    AuthenticationError,
    Capability,
    LastAdministratorError,
    Role,
)

__all__ = [
    "AccountExistsError",
    "AccountService",
    "AccountValidationError",
    "AuthenticationError",
    "Capability",
    "LastAdministratorError",
    "Role",
]
