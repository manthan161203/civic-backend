"""Legacy first-run setup paths: adapters over ``setup_service`` (use ``/api/v1/setup``)."""

from typing import Optional

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.schemas.auth_schemas import UserResponse
from app.schemas.setup_schemas import AdminSetupRequest, SetupStatusResponse
from app.services import setup_service

router = APIRouter(prefix="/setup", tags=["Setup"])


@router.get(
    "/status",
    response_model=SetupStatusResponse,
    summary="Legacy: use GET /api/v1/setup/status",
)
async def setup_status(
    session: AsyncSession = Depends(get_async_session),
) -> SetupStatusResponse:
    return await setup_service.get_status(session)


@router.post(
    "/admin",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/setup/admin",
)
async def create_first_admin(
    body: AdminSetupRequest,
    x_setup_token: Optional[str] = Header(
        None, alias="X-Setup-Token", description="Required in production; must match SETUP_TOKEN"
    ),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await setup_service.create_first_admin(session, body, x_setup_token)
