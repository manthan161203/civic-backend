"""``/api/v1/auth``: signing in (phone code, password, Google, Aadhaar), passwords, refresh and logout.

Every sign-in answers with a ``TokenResponse`` in the envelope. Requests are
rate-limited per client address, because each of these is a guessing target.
"""

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth_cookies import clear_auth_cookies, deliver_tokens, refresh_token_from
from app.core.config import settings
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.auth_schemas import (
    AadharSendOTPRequest,
    AadharSendOTPResponse,
    AadharVerifyRequest,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    GoogleLoginRequest,
    PasswordLoginRequest,
    PhoneRegistrationResponse,
    SessionTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SendOTPRequest,
    SendOTPResponse,
    TokenResponse,
    VerifyOTPRequest,
    VerifyResetCodeRequest,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Auth"])

PASSWORD_RESET_SENT_MESSAGE = (
    "If an account exists, a reset OTP has been sent."  # pragma: allowlist secret
)

INVALID: dict[int | str, dict[str, Any]] = {422: {"description": "The request is invalid"}}
WRONG_CODE: dict[int | str, dict[str, Any]] = {400: {"description": "Wrong or expired code"}}
DEACTIVATED: dict[int | str, dict[str, Any]] = {403: {"description": "The account is deactivated"}}
NOT_SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
TOO_SOON: dict[int | str, dict[str, Any]] = {
    429: {"description": "A code was sent less than a minute ago, or too many requests"}
}
SMS_DOWN: dict[int | str, dict[str, Any]] = {503: {"description": "The SMS could not be sent"}}


@router.post(
    "/send-otp",
    response_model=ApiResponse[SendOTPResponse],
    summary="Text a sign-in code to a phone number",
    responses={**TOO_SOON, **SMS_DOWN, **INVALID},
)
@limiter.limit("5/minute")
async def send_sign_in_code(
    request: Request, body: SendOTPRequest, session: AsyncSession = Depends(get_async_session)
) -> ApiResponse[SendOTPResponse]:
    sent = await auth_service.send_sign_in_code(session, body.phone)
    return ApiResponse(
        data=SendOTPResponse(
            # Says where the code went (phone or email), so the app can tell the user.
            message=sent.message,
            dev_otp=sent.code if settings.OTP_ECHO_IN_RESPONSE else None,
        )
    )


@router.post(
    "/verify-otp",
    response_model=ApiResponse[TokenResponse],
    summary="Sign in with a phone code; the first sign-in creates a citizen account",
    responses={**WRONG_CODE, **DEACTIVATED, **TOO_SOON, **INVALID},
)
@limiter.limit("10/minute")
async def sign_in_with_code(
    request: Request,
    response: Response,
    body: VerifyOTPRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.sign_in_with_code(session, body.phone, body.code)
    return ApiResponse(data=deliver_tokens(request, response, tokens))


@router.get(
    "/check-phone",
    response_model=ApiResponse[PhoneRegistrationResponse],
    summary="Whether a phone number already has an account",
    responses={**TOO_SOON, **INVALID},
)
@limiter.limit("30/minute")
async def check_phone(
    request: Request,
    phone: str = Query(..., min_length=10, max_length=16),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PhoneRegistrationResponse]:
    is_registered = await auth_service.is_phone_registered(session, phone)
    return ApiResponse(data=PhoneRegistrationResponse(is_registered=is_registered))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[None],
    summary="Create a citizen account with a password; sign in afterwards with a phone code",
    responses={409: {"description": "Phone or email already registered"}, **TOO_SOON, **INVALID},
)
@limiter.limit("10/minute")
async def register_citizen(
    request: Request, body: RegisterRequest, session: AsyncSession = Depends(get_async_session)
) -> ApiResponse[None]:
    await auth_service.register_citizen(session, body)
    return ApiResponse(message="Registration successful. Please verify your phone number.")


@router.post(
    "/login",
    response_model=ApiResponse[TokenResponse],
    summary="Sign in with a phone number or email and a password",
    responses={
        400: {"description": "The account has no password; it signs in with a code"},
        401: {"description": "Wrong identifier or password"},
        **DEACTIVATED,
        **TOO_SOON,
        **INVALID,
    },
)
@limiter.limit("10/minute")
async def sign_in_with_password(
    request: Request,
    response: Response,
    body: PasswordLoginRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.sign_in_with_password(session, body.identifier, body.password)
    return ApiResponse(data=deliver_tokens(request, response, tokens))


@router.post(
    "/forgot-password",
    response_model=ApiResponse[None],
    summary="Text a password-reset code; the answer never says whether the account exists",
    responses={**TOO_SOON, **INVALID},
)
@limiter.limit("5/minute")
async def request_password_reset(
    request: Request,
    body: ForgotPasswordRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await auth_service.request_password_reset(session, body.identifier)
    return ApiResponse(message=PASSWORD_RESET_SENT_MESSAGE)


@router.post(
    "/verify-reset-code",
    response_model=ApiResponse[None],
    summary="Check a password-reset code without using it; a wrong code counts as a guess",
    responses={**WRONG_CODE, **TOO_SOON, **INVALID},
)
@limiter.limit("10/minute")
async def verify_reset_code(
    request: Request,
    body: VerifyResetCodeRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await auth_service.verify_reset_code(session, body.phone, body.code)
    return ApiResponse(message="Code verified. Set a new password.")


@router.post(
    "/reset-password",
    response_model=ApiResponse[TokenResponse],
    summary="Set a new password with a reset code; ends every other session and signs in",
    responses={**WRONG_CODE, **TOO_SOON, **INVALID},
)
@limiter.limit("10/minute")
async def reset_password(
    request: Request,
    response: Response,
    body: ResetPasswordRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.reset_password(session, body.phone, body.code, body.new_password)
    return ApiResponse(data=deliver_tokens(request, response, tokens))


@router.post(
    "/change-password",
    response_model=ApiResponse[TokenResponse],
    summary=(
        "Change the password, or set a first one; other sessions end and this one gets new tokens"
    ),
    responses={
        400: {"description": "Wrong or missing current password"},
        **NOT_SIGNED_IN,
        **INVALID,
    },
)
async def change_password(
    request: Request,
    response: Response,
    body: ChangePasswordRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.change_password(
        session, current_user, body.current_password, body.new_password
    )
    return ApiResponse(
        data=deliver_tokens(request, response, tokens),
        message="Password changed. Other devices have been signed out.",
    )


@router.post(
    "/refresh",
    response_model=ApiResponse[TokenResponse],
    summary="Exchange a refresh token for a new pair; the old one stops working",
    responses={401: {"description": "The refresh token is invalid, expired or already used"}},
)
async def refresh_session(
    request: Request,
    response: Response,
    body: SessionTokenRequest = Body(default_factory=SessionTokenRequest),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    refresh_token = refresh_token_from(request, body.refresh_token)
    tokens = await auth_service.refresh_session(session, refresh_token)
    return ApiResponse(data=deliver_tokens(request, response, tokens))


@router.post(
    "/logout",
    response_model=ApiResponse[None],
    summary="Revoke a refresh token",
    responses=INVALID,
)
async def sign_out(
    request: Request,
    response: Response,
    body: SessionTokenRequest = Body(default_factory=SessionTokenRequest),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await auth_service.sign_out(session, refresh_token_from(request, body.refresh_token))
    clear_auth_cookies(response)
    return ApiResponse(message="Logged out successfully")


@router.post(
    "/google",
    response_model=ApiResponse[TokenResponse],
    summary="Sign in with a Google ID token",
    responses={
        401: {
            "description": (
                "Google rejected the token, or create_account is false and no account uses it"
            )
        },
        **DEACTIVATED,
        409: {
            "description": (
                "An account has this email, but the address is unconfirmed or tied to "
                "another Google account"
            )
        },
        **TOO_SOON,
    },
)
@limiter.limit("10/minute")
async def sign_in_with_google(
    request: Request,
    response: Response,
    body: GoogleLoginRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.sign_in_with_google(
        session, body.id_token, create_account=body.create_account
    )
    return ApiResponse(data=deliver_tokens(request, response, tokens))


@router.post(
    "/aadhaar/send-otp",
    response_model=ApiResponse[AadharSendOTPResponse],
    summary="Text a code to the mobile linked to an Aadhaar number",
    responses={
        400: {"description": "Not a valid Aadhaar number"},
        503: {"description": "The KYC provider is unavailable"},
        **TOO_SOON,
    },
)
@limiter.limit("5/minute")
async def send_aadhaar_code(
    request: Request, body: AadharSendOTPRequest, session: AsyncSession = Depends(get_async_session)
) -> ApiResponse[AadharSendOTPResponse]:
    provider_result = await auth_service.send_aadhaar_code(session, body.aadhaar_number)
    # Field by field: the provider's answer is third-party data, not forwarded whole.
    return ApiResponse(
        data=AadharSendOTPResponse(
            client_id=provider_result.get("client_id", ""),
            txn_id=provider_result.get("txn_id"),
            message=provider_result.get("message", "OTP sent"),
            dev_otp=provider_result.get("dev_otp") if settings.OTP_ECHO_IN_RESPONSE else None,
        )
    )


@router.post(
    "/aadhaar/verify",
    response_model=ApiResponse[TokenResponse],
    summary="Sign in with an Aadhaar code",
    responses={
        **WRONG_CODE,
        **DEACTIVATED,
        503: {"description": "The KYC provider is unavailable"},
        **TOO_SOON,
    },
)
@limiter.limit("10/minute")
async def sign_in_with_aadhaar(
    request: Request,
    response: Response,
    body: AadharVerifyRequest,
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TokenResponse]:
    tokens = await auth_service.sign_in_with_aadhaar(
        session, body.aadhaar_number, body.otp, body.txn_id
    )
    return ApiResponse(data=deliver_tokens(request, response, tokens))
