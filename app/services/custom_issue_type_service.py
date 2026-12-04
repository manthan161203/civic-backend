"""Custom issue types: labels citizens typed under "other", counted by use.

Approving one makes it a type every citizen can pick, across the state, so only the
state admin may do it; any ward admin could before.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.exceptions import AuthorizationError, ResourceNotFoundError
from app.models.user_model import User
from app.repositories.custom_issue_type_repository import CustomIssueTypeRepository
from app.schemas.custom_issue_type_schemas import CustomIssueTypeResponse


async def list_types(
    session: AsyncSession, *, is_approved: bool | None = None
) -> list[CustomIssueTypeResponse]:
    types = await CustomIssueTypeRepository(session).list_all(is_approved=is_approved)
    return [CustomIssueTypeResponse.model_validate(custom_type) for custom_type in types]


async def approve_type(
    session: AsyncSession, type_id: uuid.UUID, admin: User
) -> CustomIssueTypeResponse:
    if admin.role != UserRole.ADMIN:
        raise AuthorizationError("approve", "issue types (only the state admin can)")
    custom_type = await CustomIssueTypeRepository(session).find_by_id(type_id)
    if custom_type is None:
        raise ResourceNotFoundError("Custom issue type", type_id)
    custom_type.is_approved = True
    await session.flush()
    response = CustomIssueTypeResponse.model_validate(custom_type)
    await session.commit()
    return response
