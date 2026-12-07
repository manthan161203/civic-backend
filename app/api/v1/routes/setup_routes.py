"""``/api/v1/setup``: first-run creation of the first super admin."""

from typing import Optional

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.auth_schemas import UserResponse
from app.schemas.setup_schemas import AdminSetupRequest, SetupStatusResponse
from app.services import setup_service

router = APIRouter(prefix="/setup", tags=["Setup"])


@router.get(
    "/status",
    response_model=ApiResponse[SetupStatusResponse],
    summary="Whether the first super admin still has to be created",
)
async def get_setup_status(
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SetupStatusResponse]:
    return ApiResponse(data=await setup_service.get_status(session))


@router.post(
    "/admin",
    response_model=ApiResponse[UserResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create the first super admin; closed for good once any admin exists",
    responses={
        403: {"description": "An admin exists, or the setup token is missing or wrong"},
        409: {"description": "The phone number is already registered"},
        422: {"description": "A malformed phone, name or language"},
    },
)
async def create_first_admin(
    body: AdminSetupRequest,
    x_setup_token: Optional[str] = Header(
        None, alias="X-Setup-Token", description="Required in production; must match SETUP_TOKEN"
    ),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    admin = await setup_service.create_first_admin(session, body, x_setup_token)
    return ApiResponse(data=admin, message="Admin created. Sign in with this phone.")
