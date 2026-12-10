"""Queries for one-time codes and refresh tokens. Never commits; the auth services do."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import func, or_, select, update

from app.constants.auth import OTP_ISSUE_LOCK_NAMESPACE
from app.core.time import now_utc
from app.models.otp_model import OTP
from app.models.refresh_token_model import RefreshToken
from app.repositories.base_repository import BaseRepository


class OtpRepository(BaseRepository[OTP]):
    model = OTP

    async def lock_issuance(self, phone: str, purpose: str) -> None:
        """Make other requests issuing a code for this phone and purpose wait until this
        transaction ends, so the cooldown check and the insert act as one step."""
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    OTP_ISSUE_LOCK_NAMESPACE, func.hashtext(f"{phone}:{purpose}")
                )
            )
        )

    async def find_latest_issued_at(
        self, phone: str, purpose: str, since: datetime
    ) -> Optional[datetime]:
        """When the newest code for this phone and purpose was issued after ``since``, if any."""
        return await self.session.scalar(
            select(OTP.created_at)
            .where(OTP.phone == phone, OTP.purpose == purpose, OTP.created_at > since)
            .order_by(OTP.created_at.desc())
            .limit(1)
        )

    async def retire_unused(self, phone: str, purpose: str) -> None:
        """Mark every unused code for this phone and purpose as used."""
        await self.session.execute(
            update(OTP)
            .where(OTP.phone == phone, OTP.purpose == purpose, OTP.is_used.is_(False))
            .values(is_used=True)
        )

    async def find_active(self, phone: str, purpose: str, *, max_attempts: int) -> Optional[OTP]:
        """The newest unused, unexpired code for this phone and purpose with guesses left."""
        return await self.session.scalar(
            select(OTP)
            .where(
                OTP.phone == phone,
                OTP.purpose == purpose,
                OTP.is_used.is_(False),
                OTP.attempt_count < max_attempts,
                OTP.expires_at > now_utc(),
            )
            .order_by(OTP.created_at.desc())
            .limit(1)
        )

    async def record_wrong_guess(self, otp_id: uuid.UUID, *, max_attempts: int) -> None:
        """Count a wrong guess, and burn the code when it was the last one allowed.

        Both values are computed from the row as it is when the UPDATE runs. Writing
        a value the caller read earlier would let a wrong guess that raced a correct
        one set ``is_used`` back to false and revive a code that was already used.
        """
        await self.session.execute(
            update(OTP)
            .where(OTP.id == otp_id)
            .values(
                attempt_count=OTP.attempt_count + 1,
                is_used=or_(OTP.is_used, OTP.attempt_count + 1 >= max_attempts),
            )
            .execution_options(synchronize_session=False)
        )

    async def consume_if_unused(self, otp_id: uuid.UUID, *, max_attempts: int) -> bool:
        """Mark the code used; False when a concurrent request already did, or when
        concurrent wrong guesses used up its attempts."""
        consumed_id = await self.session.scalar(
            update(OTP)
            .where(
                OTP.id == otp_id,
                OTP.is_used.is_(False),
                OTP.attempt_count < max_attempts,
            )
            .values(is_used=True)
            .returning(OTP.id)
        )
        return consumed_id is not None


class RefreshTokenRepository(BaseRepository[RefreshToken]):
    model = RefreshToken

    async def find_valid_for_update(self, token_hash: str) -> Optional[RefreshToken]:
        """The live record for this token, locked so two refreshes cannot both rotate it."""
        return await self.session.scalar(
            select(RefreshToken)
            .where(
                RefreshToken.token_hash == token_hash,
                RefreshToken.is_revoked.is_(False),
                RefreshToken.expires_at > now_utc(),
            )
            .with_for_update()
        )

    async def find_by_hash(self, token_hash: str) -> Optional[RefreshToken]:
        """The record for this token in any state: live, rotated, signed out or expired."""
        return await self.session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        )

    async def mark_rotated(self, token_hash: str, rotated_at: datetime) -> None:
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .values(is_revoked=True, rotated_at=rotated_at)
        )

    async def revoke(self, token_hash: str) -> Optional[uuid.UUID]:
        """Revoke the token; the id of its user, or None when no such token exists."""
        return await self.session.scalar(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .values(is_revoked=True)
            .returning(RefreshToken.user_id)
        )

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> None:
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
            .values(is_revoked=True)
        )
