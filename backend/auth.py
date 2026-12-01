"""Password and bearer-token helpers for the local Payall application."""

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from models import AuthToken, User


PASSWORD_ITERATIONS = 260_000
TOKEN_LIFETIME = timedelta(hours=12)


class AuthenticationError(Exception):
    """Raised when a request does not have a valid, active login token."""


class AuthorizationError(Exception):
    """Raised when a valid user does not have the required role."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """Treat SQLite's timezone-naive datetimes as UTC and normalize all values."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Return a salted PBKDF2-SHA256 password hash suitable for storage."""
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PASSWORD_ITERATIONS),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Compare a candidate password with a stored PBKDF2-SHA256 hash."""
    try:
        algorithm, iterations, salt_b64, expected_b64 = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"), validate=True)
        expected = base64.b64decode(expected_b64.encode("ascii"), validate=True)
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
    except (AttributeError, ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def login(session: Session, username: str, password: str) -> tuple[str, User, int]:
    """Verify credentials and create one revocable, expiring bearer token."""
    normalized_username = username.strip().casefold()
    user = session.exec(
        select(User).where(User.username == normalized_username)
    ).first()
    if user is None or not verify_password(password, user.password_hash):
        raise AuthenticationError()

    raw_token = secrets.token_urlsafe(32)
    expires_at = utc_now() + TOKEN_LIFETIME
    session.add(
        AuthToken(
            user_id=user.id,
            token_hash=_token_hash(raw_token),
            expires_at=expires_at,
        )
    )
    session.commit()
    return raw_token, user, int(TOKEN_LIFETIME.total_seconds())


def user_from_authorization(session: Session, authorization: str | None) -> User:
    """Resolve a Bearer token to an active user without ever storing the raw token."""
    scheme, _, raw_token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not raw_token:
        raise AuthenticationError()
    token = session.exec(
        select(AuthToken).where(AuthToken.token_hash == _token_hash(raw_token))
    ).first()
    now = utc_now()
    if (
        token is None
        or token.revoked_at is not None
        or _as_utc(token.expires_at) <= now
    ):
        raise AuthenticationError()
    user = session.get(User, token.user_id)
    if user is None:
        raise AuthenticationError()
    return user


def logout(session: Session, authorization: str | None) -> None:
    """Revoke the supplied token. Missing or inactive tokens are rejected."""
    # Resolve first so invalid and expired tokens receive the same 401 response.
    user_from_authorization(session, authorization)
    _, _, raw_token = (authorization or "").partition(" ")
    token = session.exec(
        select(AuthToken).where(AuthToken.token_hash == _token_hash(raw_token))
    ).one()
    token.revoked_at = utc_now()
    session.add(token)
    session.commit()
