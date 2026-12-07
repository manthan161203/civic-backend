"""``/api/v1/me``: the signed-in user's own account."""

from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.auth_schemas import (
    AuthProvidersResponse,
    ChangePhoneSendOTPRequest,
    ChangePhoneVerifyRequest,
    SendOTPResponse,
    UpdateProfileRequest,
    UserResponse,
)
from app.schemas.profile_schemas import MyDataExport
from app.services import profile_service

router = APIRouter(prefix="/me", tags=["Me"])

NOT_SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
INVALID: dict[int | str, dict[str, Any]] = {422: {"description": "The request is invalid"}}
PHONE_TAKEN: dict[int | str, dict[str, Any]] = {
    409: {"description": "The phone number belongs to another account"}
}


@router.get(
    "",
    response_model=ApiResponse[UserResponse],
    summary="The signed-in user's profile",
    responses=NOT_SIGNED_IN,
)
async def get_my_profile(
    current_user: User = Depends(get_current_user_async),
) -> ApiResponse[UserResponse]:
    return ApiResponse(data=UserResponse.model_validate(current_user))


@router.patch(
    "",
    response_model=ApiResponse[UserResponse],
    summary="Change the fields sent; a home ward is for citizens only",
    responses={
        **NOT_SIGNED_IN,
        403: {"description": "Only citizens choose their ward"},
        404: {"description": "The ward does not exist"},
        409: {"description": "The email or phone belongs to another account"},
        **INVALID,
    },
)
async def update_my_profile(
    body: UpdateProfileRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    user = await profile_service.update_profile(session, current_user, body)
    return ApiResponse(data=UserResponse.model_validate(user), message="Profile updated")


@router.get(
    "/providers",
    response_model=ApiResponse[AuthProvidersResponse],
    summary="Which sign-in methods are linked to this account",
    responses=NOT_SIGNED_IN,
)
async def get_my_auth_providers(
    current_user: User = Depends(get_current_user_async),
) -> ApiResponse[AuthProvidersResponse]:
    return ApiResponse(data=profile_service.describe_auth_providers(current_user))


@router.post(
    "/photo",
    response_model=ApiResponse[UserResponse],
    summary="Upload a profile photo (JPEG, PNG, WebP or GIF)",
    responses={
        **NOT_SIGNED_IN,
        422: {"description": "Not an image, or larger than the limit"},
        503: {"description": "Photo storage is unavailable"},
    },
)
async def upload_my_photo(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    user = await profile_service.update_profile_photo(
        session, current_user, await file.read(), file.filename or "photo"
    )
    return ApiResponse(data=UserResponse.model_validate(user), message="Photo updated")


@router.post(
    "/phone/send-otp",
    response_model=ApiResponse[SendOTPResponse],
    summary="Text a code to a new phone number before switching to it",
    responses={
        **NOT_SIGNED_IN,
        **PHONE_TAKEN,
        429: {"description": "A code was sent less than a minute ago"},
        503: {"description": "The SMS could not be sent"},
        **INVALID,
    },
)
@limiter.limit("3/minute")
async def send_phone_change_code(
    request: Request,
    body: ChangePhoneSendOTPRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SendOTPResponse]:
    sent = await profile_service.send_phone_change_code(session, current_user, body.new_phone)
    return ApiResponse(
        data=SendOTPResponse(
            message="OTP sent to new phone number",
            dev_otp=sent.code if settings.OTP_ECHO_IN_RESPONSE else None,
        )
    )


@router.post(
    "/phone/verify",
    response_model=ApiResponse[UserResponse],
    summary="Switch to the new phone number with its code; every session ends",
    responses={
        **NOT_SIGNED_IN,
        400: {"description": "Wrong or expired code"},
        **PHONE_TAKEN,
        **INVALID,
    },
)
@limiter.limit("10/minute")
async def change_my_phone(
    request: Request,
    body: ChangePhoneVerifyRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    user = await profile_service.change_phone(session, current_user, body.new_phone, body.code)
    return ApiResponse(data=UserResponse.model_validate(user), message="Phone number changed")


@router.delete(
    "",
    response_model=ApiResponse[None],
    summary="Delete the account: deactivate it, end every session, delete personal records",
    responses=NOT_SIGNED_IN,
)
async def delete_my_account(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await profile_service.delete_account(session, current_user)
    return ApiResponse(message="Account deleted successfully")


@router.get(
    "/export",
    response_model=ApiResponse[MyDataExport],
    summary="Everything held about the signed-in user",
    responses={**NOT_SIGNED_IN, 429: {"description": "More than 3 exports in an hour"}},
)
@limiter.limit("3/hour")
async def export_my_data(
    request: Request,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[MyDataExport]:
    return ApiResponse(data=await profile_service.export_my_data(session, current_user))
