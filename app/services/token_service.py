"""Access and refresh tokens: issue, rotate and revoke.

Refresh tokens are JWTs whose SHA-256 hash is stored in ``refresh_tokens``, so
each one can be revoked on its own (logout) or all at once (password change,
deactivation). A refresh token is valid only while its signature holds AND its
record is unrevoked and unexpired. Access tokens are stateless; retiring them
is ``users.tokens_valid_from``, which ``get_current_user`` checks.

These functions never commit, except where noted; the calling service owns the
transaction, so rotation (revoke the old token, store the new one) is atomic.
"""

import hashlib
import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from jose import JWTError, jwt
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import get_logger
from app.core.security import create_access_token
from app.core.time import now_utc
from app.models.refresh_token_model import RefreshToken
from app.models.user_model import User
from app.repositories.auth_repository import RefreshTokenRepository

logger = get_logger(__name__)

REFRESH_TOKEN_EXPIRE_DAYS = 30
OTP_LENGTH = 6
REFRESH_TOKEN_TYPE = "refresh"


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str


def generate_otp() -> str:
    """A random 6-digit code from the CSPRNG (``secrets``), never ``random``."""
    return "".join(secrets.choice(string.digits) for _ in range(OTP_LENGTH))


def hash_refresh_token(token: str) -> str:
    """SHA-256 of the token, so a database leak does not hand out live tokens."""
    return hashlib.sha256(token.encode()).hexdigest()


def read_refresh_token_subject(token: str) -> Optional[str]:
    """The user id in a well-signed, unexpired refresh token, or None. Does not check revocation."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError as error:
        logger.warning("Refresh token rejected: %s", error)
        return None
    if payload.get("type") != REFRESH_TOKEN_TYPE:
        logger.warning("Refresh token rejected: wrong token type")
        return None
    subject = payload.get("sub")
    return str(subject) if subject else None


def _new_refresh_token(user_id: uuid.UUID) -> tuple[str, RefreshToken]:
    expires_at = now_utc() + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    token = jwt.encode(
        {
            "sub": str(user_id),
            "type": REFRESH_TOKEN_TYPE,
            "exp": expires_at,
            "jti": secrets.token_urlsafe(16),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    record = RefreshToken(
        user_id=user_id, token_hash=hash_refresh_token(token), expires_at=expires_at
    )
    return token, record


def issue_token_pair(session: AsyncSession, user_id: uuid.UUID) -> TokenPair:
    """A new access token and a stored refresh token for ``user_id``. Adds to the session; never commits."""
    refresh_token, record = _new_refresh_token(user_id)
    session.add(record)
    return TokenPair(
        access_token=create_access_token({"sub": str(user_id)}), refresh_token=refresh_token
    )


async def claim_refresh_token(session: AsyncSession, token: str) -> Optional[str]:
    """Lock and revoke a live refresh token; returns its user id, or None when it is not live.

    Locked with FOR UPDATE, so of two concurrent refreshes with one token only
    the first rotates it. Never commits.
    """
    user_id = read_refresh_token_subject(token)
    if user_id is None:
        return None
    repository = RefreshTokenRepository(session)
    token_hash = hash_refresh_token(token)
    if await repository.find_valid_for_update(token_hash) is None:
        logger.warning("Refresh token is revoked, expired or unknown")
        return None
    await repository.revoke(token_hash)
    return user_id


async def revoke_refresh_token(session: AsyncSession, token: str) -> Optional[uuid.UUID]:
    """Revoke one refresh token (logout); the id of its user, if it existed. Never commits."""
    return await RefreshTokenRepository(session).revoke(hash_refresh_token(token))


async def end_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Revoke every refresh token and retire every access token issued so far. Never commits.

    The caller sets nothing else: ``tokens_valid_from`` is bumped on the user
    row here, so tokens minted after this call are the only ones that work.
    """
    await RefreshTokenRepository(session).revoke_all_for_user(user_id)
    user = await session.get(User, user_id)
    if user is not None:
        user.tokens_valid_from = now_utc()
        # No session is left on any device, so no device should get this account's pushes.
        user.fcm_token = None


def revoke_all_user_tokens(user_id: str, db: Session) -> None:
    """Sync twin of the refresh-token half of ``end_all_sessions``, for the legacy admin routes.

    ``app/routes/admin.py`` still runs on the sync session. This goes when the
    admin domain moves to /api/v1 (roadmap P4, admin 2). Commits.
    """
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
        .values(is_revoked=True)
    )
    # A deactivated account kept its device token, so its pushes still arrived (B23).
    db.execute(update(User).where(User.id == user_id).values(fcm_token=None))
    db.commit()
    logger.info("Revoked every refresh token for user %s", user_id)
