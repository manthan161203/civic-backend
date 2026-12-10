"""The signed-in user's own account: profile edits, photo, phone change, deletion and data export.

Owns the transaction for every write.
"""

import asyncio
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import flush_or_conflict
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.location_model import Ward
from app.models.user_model import User
from app.repositories.account_repository import AccountRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth_schemas import AuthProvidersResponse, UpdateProfileRequest
from app.schemas.profile_schemas import (
    ExportedBadge,
    ExportedIssue,
    ExportedNotification,
    ExportedProfile,
    ExportedRewardTransaction,
    MyDataExport,
)
from app.services.auth_service import (
    INVALID_CODE_MESSAGE,
    SentCode,
    normalize_phone,
    send_phone_code,
)
from app.services.otp_service import OtpPurpose, consume_otp
from app.integrations.storage.storage_client import delete_image, upload_image_or_raise
from app.services.token_service import end_all_sessions

logger = get_logger(__name__)

PHONE_TAKEN_MESSAGE = "Phone number already registered to another account"
PHONE_NEEDS_CODE_MESSAGE = (
    "To change your phone number, verify the new number with a code sent to it."
)

# Fields a user may set on their own profile without further checks.
FREELY_EDITABLE_FIELDS = ("name", "ward", "language", "fcm_token", "latitude", "longitude")


def describe_auth_providers(user: User) -> AuthProvidersResponse:
    return AuthProvidersResponse(
        phone=user.phone,
        email=user.email,
        google_linked=user.google_id is not None,
        aadhar_verified=user.aadhar_verified,
    )


async def update_profile(session: AsyncSession, user: User, request: UpdateProfileRequest) -> User:
    """Change the fields that were sent. A home ward is for citizens only: for
    every other role ``ward_id`` is the jurisdiction an admin assigns."""
    repository = UserRepository(session)
    changes = request.model_dump(exclude_none=True)
    if "ward_id" in changes:
        if user.role != UserRole.CITIZEN:
            raise ForbiddenError(
                "Your jurisdiction is assigned by an administrator and cannot be changed here"
            )
        if await session.get(Ward, changes["ward_id"]) is None:
            raise ResourceNotFoundError("Ward", changes["ward_id"])
        user.ward_id = changes["ward_id"]
    # The ward text of a worker routes new issues to them, so only an admin sets it.
    if "ward" in changes and user.role != UserRole.CITIZEN and changes["ward"] != user.ward:
        raise ForbiddenError(
            "Your jurisdiction is assigned by an administrator and cannot be changed here"
        )
    if "email" in changes:
        if await repository.is_email_taken(changes["email"], except_user_id=user.id):
            raise ConflictError("Email already in use by another account")
        if changes["email"] != user.email:
            # An address the user types is unproven until a code sent to it is used.
            user.email_verified_at = None
        user.email = changes["email"]
        await flush_or_conflict(session, "Email already in use by another account")
    # The phone is only ever changed by proving the new number with a code
    # (send_phone_change_code, change_phone). Taking it from here let anyone
    # claim an unregistered number, and its owner later signed in to that
    # account. The current number is still accepted, because older app builds
    # send it back with every edit.
    if "phone" in changes and changes["phone"] != user.phone:
        raise InvalidRequestError(PHONE_NEEDS_CODE_MESSAGE)
    if changes.get("fcm_token"):
        # Two accounts held one phone's token, so the one signed in before kept
        # getting pushes on the phone the other person now uses (B23).
        await repository.release_push_token(changes["fcm_token"], keep_user_id=user.id)
    for field_name in FREELY_EDITABLE_FIELDS:
        if field_name in changes:
            setattr(user, field_name, changes[field_name])
    await session.commit()
    await session.refresh(user)
    logger.info("Profile updated for user %s", user.id)
    return user


async def update_profile_photo(
    session: AsyncSession, user: User, file_bytes: bytes, filename: str
) -> User:
    """Store the photo and point the profile at it. ``upload_image_or_raise`` checks
    that the bytes are an image and raises when storage fails."""
    photo_url = await asyncio.to_thread(
        upload_image_or_raise, file_bytes=file_bytes, filename=filename, user_id=str(user.id)
    )
    user.profile_photo_url = photo_url
    await session.commit()
    await session.refresh(user)
    logger.info("Profile photo updated for user %s", user.id)
    return user


async def send_phone_change_code(session: AsyncSession, user: User, new_phone: str) -> SentCode:
    """Text a code to the new number, to prove the user has it (always by SMS, never email)."""
    if await UserRepository(session).is_phone_taken(new_phone, except_user_id=user.id):
        raise ConflictError(PHONE_TAKEN_MESSAGE)
    return await send_phone_code(session, new_phone, OtpPurpose.PHONE_CHANGE)


async def change_phone(session: AsyncSession, user: User, new_phone: str, code: str) -> User:
    """Switch to the new number with its code and end every session on every device."""
    if await UserRepository(session).is_phone_taken(new_phone, except_user_id=user.id):
        raise ConflictError(PHONE_TAKEN_MESSAGE)
    if not await consume_otp(session, new_phone, OtpPurpose.PHONE_CHANGE, code):
        raise InvalidRequestError(INVALID_CODE_MESSAGE)
    user.phone = new_phone
    await flush_or_conflict(session, PHONE_TAKEN_MESSAGE)
    await end_all_sessions(session, user.id)
    await session.commit()
    await session.refresh(user)
    logger.info("User %s changed their phone number; every session ended", user.id)
    return user


async def delete_account(session: AsyncSession, user: User) -> None:
    """Deactivate the account, end every session and delete what is personal.

    Issues the user reported stay, for the audit trail; their unfinished work
    assignments go back to the open pool. The account row stays so those issues keep a
    reporter, but nothing on it identifies the person any more, and the phone number,
    email and Google account are free to open a new account. The profile photo file is
    deleted too, after the commit, so a failed commit never leaves an account pointing at a
    missing photo.
    """
    photo_url = user.profile_photo_url
    repository = AccountRepository(session)
    await end_all_sessions(session, user.id)
    deleted_counts = await repository.delete_personal_records(user.id)
    released_issue_count = await repository.release_open_assignments(user.id)
    user.is_active = False
    user.must_change_password = False
    user.invitation_sent_at = None
    user.phone = None
    user.email = None
    user.email_verified_at = None
    user.name = None
    user.google_id = None
    user.aadhar_hash = None
    user.aadhar_verified = False
    user.password_hash = None
    user.profile_photo_url = None
    await session.commit()
    logger.info(
        "Account %s deleted: %s rows removed, %d assignments released",
        user.id,
        deleted_counts,
        released_issue_count,
    )
    if photo_url and not await asyncio.to_thread(delete_image, photo_url):
        logger.warning("Account %s deleted, but its profile photo file was not removed", user.id)


async def delete_account_on_request(
    session: AsyncSession, *, phone: str | None = None, email: str | None = None
) -> uuid.UUID | None:
    """Delete the account a person asked support to delete, found by phone or email.

    The same deletion as ``DELETE /api/v1/me`` (``delete_account``), for people who cannot
    do it in the app: workers, who have no delete button, and anyone who lost access.
    Returns the deleted account's id, or None when no active account matches.
    """
    repository = UserRepository(session)
    user = None
    if phone:
        user = await repository.find_by_phone(normalize_phone(phone))
    elif email:
        user = await repository.find_by_email(email.strip())
    if user is None or not user.is_active:
        return None
    user_id: uuid.UUID = user.id
    await delete_account(session, user)
    return user_id


async def export_my_data(session: AsyncSession, user: User) -> MyDataExport:
    """Everything held about the user, for the right of access."""
    repository = AccountRepository(session)
    user_id: uuid.UUID = user.id
    return MyDataExport(
        exported_at=now_utc(),
        profile=ExportedProfile(
            id=user.id,
            phone=user.phone,
            email=user.email,
            name=user.name,
            role=user.role,
            ward=user.ward,
            language=user.language,
            aadhar_verified=user.aadhar_verified,
            google_linked=user.google_id is not None,
            created_at=user.created_at,
        ),
        issues_reported=[
            ExportedIssue.model_validate(issue)
            for issue in await repository.list_reported_issues(user_id)
        ],
        notifications=[
            ExportedNotification.model_validate(notification)
            for notification in await repository.list_recent_notifications(user_id)
        ],
        reward_transactions=[
            ExportedRewardTransaction.model_validate(transaction)
            for transaction in await repository.list_reward_transactions(user_id)
        ],
        badges_earned=[
            ExportedBadge.model_validate(badge) for badge in await repository.list_badges(user_id)
        ],
    )
