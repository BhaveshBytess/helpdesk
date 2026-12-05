"""Password hashing using the Python standard library's scrypt implementation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass


class PasswordHashError(ValueError):
    """Raised for an invalid password-hash encoding or password policy input."""


@dataclass(frozen=True)
class PasswordHasher:
    """Hash passwords with salted, memory-hard scrypt and constant-time checks."""

    n: int = 2**14
    r: int = 8
    p: int = 1
    salt_bytes: int = 16
    digest_bytes: int = 32

    def hash(self, password: str) -> str:
        _validate_password(password)
        salt = secrets.token_bytes(self.salt_bytes)
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=self.n,
            r=self.r,
            p=self.p,
            dklen=self.digest_bytes,
        )
        return "$".join(
            (
                "scrypt",
                f"n={self.n},r={self.r},p={self.p}",
                _encode(salt),
                _encode(digest),
            )
        )

    def verify(self, password: str, encoded: str) -> bool:
        if (
            not isinstance(password, str)
            or len(password) > 1024
            or not isinstance(encoded, str)
        ):
            return False
        try:
            algorithm, parameters, salt_text, digest_text = encoded.split("$")
            if algorithm != "scrypt":
                return False
            values = dict(part.split("=", 1) for part in parameters.split(","))
            n = int(values["n"])
            r = int(values["r"])
            p = int(values["p"])
            salt = _decode(salt_text)
            expected = _decode(digest_text)
            _validate_parameters(n, r, p, salt, expected)
            actual = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=len(expected),
            )
        except (ValueError, KeyError, TypeError, UnicodeError):
            return False
        return hmac.compare_digest(actual, expected)


def _validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < 12:
        raise PasswordHashError("password must be at least 12 characters")
    if len(password) > 1024:
        raise PasswordHashError("password must be at most 1024 characters")


def _validate_parameters(n: int, r: int, p: int, salt: bytes, digest: bytes) -> None:
    if n < 2**10 or n > 2**20 or n & (n - 1) or not 1 <= r <= 32 or not 1 <= p <= 8:
        raise ValueError("unsupported scrypt parameters")
    if not 8 <= len(salt) <= 64 or not 16 <= len(digest) <= 128:
        raise ValueError("invalid scrypt salt or digest")


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
