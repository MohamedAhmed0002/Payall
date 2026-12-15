"""Password and bearer-token helpers for the local Payall application."""

from collections import OrderedDict
from collections.abc import Callable
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
import time

from pwdlib import PasswordHash
from pwdlib.exceptions import HashVerificationError, UnknownHashError
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from errors import PayallError
from models import AuthToken, Payment, SignupInput, User, UserSubscription


TOKEN_LIFETIME = timedelta(hours=12)
password_hash = PasswordHash.recommended()
DUMMY_HASH = password_hash.hash("unused-unknown-account-password")


class AuthenticationError(Exception):
    """Raised when a request does not have a valid, active login token."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """Treat SQLite's timezone-naive datetimes as UTC and normalize all values."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def hash_password(password: str) -> str:
    """Return a secure password hash suitable for storage."""
    return password_hash.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    """Compare a candidate password with a stored password hash."""
    if not stored_hash:
        return False
    try:
        return password_hash.verify(password, stored_hash)
    except (HashVerificationError, UnknownHashError, ValueError, TypeError):
        return False


def validate_password(password: str, field: str = "password") -> None:
    """Enforce the password length rule used by signup and password changes."""
    if not 15 <= len(password) <= 128:
        raise PayallError("invalid_password", field)


def register(session: Session, payload: SignupInput) -> User:
    """Validate and create an account without starting a login session."""
    name = payload.name.strip()
    email = payload.email.strip().lower()
    username = payload.username.strip().casefold()

    if not 1 <= len(name) <= 60:
        raise PayallError("invalid_name", "name")
    email_parts = email.split("@")
    if (
        len(email) > 254
        or len(email_parts) != 2
        or "." not in email_parts[1]
    ):
        raise PayallError("invalid_email", "email")
    if re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", username) is None:
        raise PayallError("invalid_username", "username")
    validate_password(payload.password)

    if session.exec(select(User).where(User.username == username)).first() is not None:
        raise PayallError("username_taken", "username", status=409)
    if session.exec(select(User).where(User.email == email)).first() is not None:
        raise PayallError("email_taken", "email", status=409)

    user = User(
        name=name,
        email=email,
        username=username,
        password_hash=hash_password(payload.password),
        role="admin",
        currency="CHF",
        reminder_days=7,
        created_at=utc_now(),
    )
    try:
        session.add(user)
        session.commit()
        session.refresh(user)
    except IntegrityError:
        session.rollback()
        if session.exec(select(User).where(User.username == username)).first() is not None:
            raise PayallError("username_taken", "username", status=409)
        if session.exec(select(User).where(User.email == email)).first() is not None:
            raise PayallError("email_taken", "email", status=409)
        raise
    return user


class LoginAttempts:
    """Track failed login attempts in memory, independently per username."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._attempts: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def is_blocked(self, username: str) -> bool:
        key = username.strip().casefold()
        attempt = self._attempts.get(key)
        if attempt is None:
            return False
        first_attempt, failures = attempt
        if self.clock() >= first_attempt + 60:
            del self._attempts[key]
            return False
        return failures >= 5

    def record_failure(self, username: str) -> None:
        key = username.strip().casefold()
        now = self.clock()
        attempt = self._attempts.get(key)
        if attempt is None or now >= attempt[0] + 60:
            if attempt is not None:
                del self._attempts[key]
            if len(self._attempts) >= 1000:
                self._attempts.popitem(last=False)
            self._attempts[key] = (now, 1)
            return
        first_attempt, failures = attempt
        self._attempts[key] = (first_attempt, failures + 1)

    def clear(self, username: str) -> None:
        self._attempts.pop(username.strip().casefold(), None)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def login(session: Session, username: str, password: str) -> tuple[str, User, int]:
    """Verify credentials and create one revocable, expiring bearer token."""
    normalized_username = username.strip().casefold()
    user = session.exec(
        select(User).where(User.username == normalized_username)
    ).first()
    if user is None:
        # Check a hash even when the username does not exist, so the response time does not
        # reveal which usernames exist.
        verify_password(password, DUMMY_HASH)
        raise AuthenticationError()
    if not verify_password(password, user.password_hash):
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


def active_session_count(session: Session, user_id: int) -> int:
    """Count unrevoked, unexpired tokens for one user."""
    now = utc_now()
    tokens = session.exec(
        select(AuthToken).where(
            AuthToken.user_id == user_id,
            AuthToken.revoked_at.is_(None),
        )
    ).all()
    return sum(_as_utc(token.expires_at) > now for token in tokens)


def _current_token_hash(authorization: str | None) -> str:
    _, _, raw_token = (authorization or "").partition(" ")
    return _token_hash(raw_token)


def _revoke_other_tokens(
    session: Session,
    user_id: int,
    authorization: str | None,
) -> None:
    current_hash = _current_token_hash(authorization)
    revoked_at = utc_now()
    tokens = session.exec(
        select(AuthToken).where(AuthToken.user_id == user_id)
    ).all()
    for token in tokens:
        if token.token_hash != current_hash and token.revoked_at is None:
            token.revoked_at = revoked_at
            session.add(token)
    session.commit()


def change_password(
    session: Session,
    user: User,
    authorization: str | None,
    current_password: str,
    new_password: str,
) -> None:
    """Change a user's password and invalidate every other session."""
    if not verify_password(current_password, user.password_hash):
        raise PayallError("wrong_password", "current_password", status=403)
    validate_password(new_password, "new_password")

    user.password_hash = hash_password(new_password)
    session.add(user)
    _revoke_other_tokens(session, user.id, authorization)


def logout_other_sessions(
    session: Session,
    user_id: int,
    authorization: str | None,
) -> None:
    """Revoke every token except the one used by this request."""
    _revoke_other_tokens(session, user_id, authorization)


def delete_account(session: Session, user: User, password: str) -> None:
    """Delete an account and its private data in one ordered transaction."""
    if not verify_password(password, user.password_hash):
        raise PayallError("wrong_password", "password", status=403)

    session.exec(
        delete(Payment).where(
            Payment.subscription_id.in_(
                select(UserSubscription.id).where(UserSubscription.user_id == user.id)
            )
        )
    )
    session.exec(delete(UserSubscription).where(UserSubscription.user_id == user.id))
    session.exec(delete(AuthToken).where(AuthToken.user_id == user.id))
    session.exec(delete(User).where(User.id == user.id))
    session.commit()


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
