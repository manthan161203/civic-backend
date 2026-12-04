"""Queries for one-time codes and refresh tokens. Never commits; the auth services do."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import select, update

from app.core.time import now_utc
from app.models.otp_model import OTP
from app.models.refresh_token_model import RefreshToken
from app.repositories.base_repository import BaseRepository


class OtpRepository(BaseRepository[OTP]):
    model = OTP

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

    async def find_active(self, phone: str, purpose: str) -> Optional[OTP]:
        """The newest unused, unexpired code for this phone and purpose."""
        return await self.session.scalar(
            select(OTP)
            .where(
                OTP.phone == phone,
                OTP.purpose == purpose,
                OTP.is_used.is_(False),
                OTP.expires_at > now_utc(),
            )
            .order_by(OTP.created_at.desc())
            .limit(1)
        )

    async def record_wrong_guess(self, otp_id: uuid.UUID, *, should_burn: bool) -> None:
        await self.session.execute(
            update(OTP)
            .where(OTP.id == otp_id)
            .values(attempt_count=OTP.attempt_count + 1, is_used=should_burn)
        )

    async def consume_if_unused(self, otp_id: uuid.UUID) -> bool:
        """Mark the code used; False when a concurrent request already did."""
        consumed_id = await self.session.scalar(
            update(OTP)
            .where(OTP.id == otp_id, OTP.is_used.is_(False))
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

    async def revoke(self, token_hash: str) -> bool:
        revoked_id = await self.session.scalar(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .values(is_revoked=True)
            .returning(RefreshToken.id)
        )
        return revoked_id is not None

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> None:
        await self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
            .values(is_revoked=True)
        )
