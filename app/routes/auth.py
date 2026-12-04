"""Legacy ``/auth`` paths: thin adapters over ``auth_service`` and ``profile_service``.

They keep the old contract (bare bodies, ``{"exists": ...}``, ``{"message": ...}``)
for app builds that predate ``/api/v1/auth`` and ``/api/v1/me``, and go away in
roadmap P6. New code calls the versioned paths.
"""

from fastapi import APIRouter, Depends, File, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.auth_schemas import (
    AadharSendOTPRequest,
    AadharSendOTPResponse,
    AadharVerifyRequest,
    AuthProvidersResponse,
    ChangePasswordRequest,
    ChangePhoneSendOTPRequest,
    ChangePhoneVerifyRequest,
    ForgotPasswordRequest,
    GoogleLoginRequest,
    PasswordLoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SendOTPRequest,
    SendOTPResponse,
    TokenResponse,
    UpdateProfileRequest,
    UserResponse,
    VerifyOTPRequest,
)
from app.services import auth_service, profile_service

router = APIRouter(prefix="/auth", tags=["Auth (legacy)"])


# ── Signing in ────────────────────────────────────────────────────────────────


@router.post(
    "/send-otp",
    response_model=SendOTPResponse,
    # Without the echo the field is left out, not sent as null.
    response_model_exclude_none=True,
    summary="Legacy: use POST /api/v1/auth/send-otp",
)
@limiter.limit("5/minute")
async def send_otp_route(
    request: Request, body: SendOTPRequest, session: AsyncSession = Depends(get_async_session)
) -> SendOTPResponse:
    code = await auth_service.send_sign_in_code(session, body.phone)
    return SendOTPResponse(
        message="OTP sent successfully", dev_otp=code if settings.OTP_ECHO_IN_RESPONSE else None
    )


@router.post(
    "/verify-otp", response_model=TokenResponse, summary="Legacy: use POST /api/v1/auth/verify-otp"
)
@limiter.limit("10/minute")
async def verify_otp_route(
    request: Request, body: VerifyOTPRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.sign_in_with_code(session, body.phone, body.code)


@router.post(
    "/google", response_model=TokenResponse, summary="Legacy: use POST /api/v1/auth/google"
)
@limiter.limit("10/minute")
async def google_login(
    request: Request, body: GoogleLoginRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.sign_in_with_google(session, body.id_token)


@router.post(
    "/aadhar/send-otp",
    response_model=AadharSendOTPResponse,
    response_model_exclude_none=True,
    summary="Legacy: use POST /api/v1/auth/aadhaar/send-otp",
)
@limiter.limit("5/minute")
async def aadhar_send_otp(
    request: Request, body: AadharSendOTPRequest, session: AsyncSession = Depends(get_async_session)
) -> AadharSendOTPResponse:
    provider_result = await auth_service.send_aadhaar_code(session, body.aadhaar_number)
    return AadharSendOTPResponse(
        client_id=provider_result.get("client_id", ""),
        txn_id=provider_result.get("txn_id"),
        message=provider_result.get("message", "OTP sent"),
        dev_otp=provider_result.get("dev_otp") if settings.OTP_ECHO_IN_RESPONSE else None,
    )


@router.post(
    "/aadhar/verify",
    response_model=TokenResponse,
    summary="Legacy: use POST /api/v1/auth/aadhaar/verify",
)
@limiter.limit("10/minute")
async def aadhar_verify_otp(
    request: Request, body: AadharVerifyRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.sign_in_with_aadhaar(
        session, body.aadhaar_number, body.otp, body.txn_id
    )


@router.get("/check-phone", summary="Legacy: use GET /api/v1/auth/check-phone")
@limiter.limit("30/minute")
async def check_phone(
    request: Request, phone: str, session: AsyncSession = Depends(get_async_session)
) -> dict:
    return {"exists": await auth_service.is_phone_registered(session, phone)}


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/auth/register",
)
@limiter.limit("10/minute")
async def register_citizen(
    request: Request, body: RegisterRequest, session: AsyncSession = Depends(get_async_session)
) -> dict:
    await auth_service.register_citizen(session, body)
    return {"message": "Registration successful. Please verify your phone number."}


@router.post("/login", response_model=TokenResponse, summary="Legacy: use POST /api/v1/auth/login")
@limiter.limit("10/minute")
async def login_with_password(
    request: Request, body: PasswordLoginRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.sign_in_with_password(session, body.identifier, body.password)


# ── Passwords ─────────────────────────────────────────────────────────────────


@router.post("/forgot-password", summary="Legacy: use POST /api/v1/auth/forgot-password")
@limiter.limit("5/minute")
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    await auth_service.request_password_reset(session, body.identifier)
    return {"message": "If an account exists, a reset OTP has been sent."}


@router.post(
    "/reset-password",
    response_model=TokenResponse,
    summary="Legacy: use POST /api/v1/auth/reset-password",
)
@limiter.limit("10/minute")
async def reset_password(
    request: Request, body: ResetPasswordRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.reset_password(session, body.phone, body.code, body.new_password)


@router.post("/change-password", summary="Legacy: use POST /api/v1/auth/change-password")
async def change_password(
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    await auth_service.change_password(
        session, current_user, body.current_password, body.new_password
    )
    return {
        "message": "Password changed successfully. Please sign in again.",
        "sessions_revoked": True,
    }


# ── Tokens ────────────────────────────────────────────────────────────────────


@router.post(
    "/refresh", response_model=TokenResponse, summary="Legacy: use POST /api/v1/auth/refresh"
)
async def refresh_token_route(
    body: RefreshTokenRequest, session: AsyncSession = Depends(get_async_session)
) -> TokenResponse:
    return await auth_service.refresh_session(session, body.refresh_token)


@router.post("/logout", summary="Legacy: use POST /api/v1/auth/logout")
async def logout(
    body: RefreshTokenRequest, session: AsyncSession = Depends(get_async_session)
) -> dict:
    await auth_service.sign_out(session, body.refresh_token)
    return {"message": "Logged out successfully"}


# ── Profile and account ───────────────────────────────────────────────────────


@router.get("/me", response_model=UserResponse, summary="Legacy: use GET /api/v1/me")
async def get_me(current_user: User = Depends(get_current_user_async)) -> UserResponse:
    return UserResponse.model_validate(current_user)


@router.put("/profile", response_model=UserResponse, summary="Legacy: use PATCH /api/v1/me")
async def update_profile(
    body: UpdateProfileRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    user = await profile_service.update_profile(session, current_user, body)
    return UserResponse.model_validate(user)


@router.get(
    "/providers",
    response_model=AuthProvidersResponse,
    summary="Legacy: use GET /api/v1/me/providers",
)
async def get_auth_providers(
    current_user: User = Depends(get_current_user_async),
) -> AuthProvidersResponse:
    return profile_service.describe_auth_providers(current_user)


@router.delete("/account", summary="Legacy: use DELETE /api/v1/me")
async def delete_account(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    await profile_service.delete_account(session, current_user)
    return {"message": "Account deleted successfully"}


@router.post(
    "/profile/photo", response_model=UserResponse, summary="Legacy: use POST /api/v1/me/photo"
)
async def upload_profile_photo(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    user = await profile_service.update_profile_photo(
        session, current_user, await file.read(), file.filename or "photo"
    )
    return UserResponse.model_validate(user)


@router.post("/phone/change/send-otp", summary="Legacy: use POST /api/v1/me/phone/send-otp")
@limiter.limit("3/minute")
async def phone_change_send_otp(
    request: Request,
    body: ChangePhoneSendOTPRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    await profile_service.send_phone_change_code(session, current_user, body.new_phone)
    return {"message": "OTP sent to new phone number"}


@router.post(
    "/phone/change/verify",
    response_model=UserResponse,
    summary="Legacy: use POST /api/v1/me/phone/verify",
)
@limiter.limit("10/minute")
async def phone_change_verify(
    request: Request,
    body: ChangePhoneVerifyRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    user = await profile_service.change_phone(session, current_user, body.new_phone, body.code)
    return UserResponse.model_validate(user)


@router.get("/me/export", summary="Legacy: use GET /api/v1/me/export")
@limiter.limit("3/hour")
async def export_my_data(
    request: Request,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    export = await profile_service.export_my_data(session, current_user)
    return export.model_dump(mode="json")
