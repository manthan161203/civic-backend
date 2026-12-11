"""Custom issue types: labels citizens typed under "other", counted by use.

Approving one makes it a type every citizen can pick, across the state, so only the
state admin may do it; any ward admin could before. The state admin can also take an
approval back, rename a type, or delete it (B58: one wrong click offered a label to every
citizen for good).

Deleting removes the row. A citizen who types the same label again starts a new,
unapproved entry with one use (``CustomIssueTypeRepository.count_use``), so a deleted type
is never offered again unless an admin approves it again. Issues keep the label they were
filed with; no issue points at the row.
"""

import re
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    ResourceNotFoundError,
    ValidationError,
)
from app.models.custom_issue_type_model import CustomIssueType
from app.models.user_model import User
from app.repositories.custom_issue_type_repository import CustomIssueTypeRepository
from app.schemas.custom_issue_type_schemas import CustomIssueTypeResponse


def build_custom_type_slug(label: str) -> str:
    """The key a label is counted under: lower case, runs of anything else as one ``_``."""
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


async def list_types(
    session: AsyncSession, *, is_approved: bool | None = None
) -> list[CustomIssueTypeResponse]:
    types = await CustomIssueTypeRepository(session).list_all(is_approved=is_approved)
    return [CustomIssueTypeResponse.model_validate(custom_type) for custom_type in types]


def _ensure_state_admin(admin: User, action: str) -> None:
    if admin.role != UserRole.ADMIN:
        raise AuthorizationError(action, "issue types (only the state admin can)")


async def _get_type(session: AsyncSession, type_id: uuid.UUID) -> CustomIssueType:
    custom_type = await CustomIssueTypeRepository(session).find_by_id(type_id)
    if custom_type is None:
        raise ResourceNotFoundError("Custom issue type", type_id)
    return custom_type


async def _save(session: AsyncSession, custom_type: CustomIssueType) -> CustomIssueTypeResponse:
    await session.flush()
    response = CustomIssueTypeResponse.model_validate(custom_type)
    await session.commit()
    return response


async def approve_type(
    session: AsyncSession, type_id: uuid.UUID, admin: User
) -> CustomIssueTypeResponse:
    _ensure_state_admin(admin, "approve")
    custom_type = await _get_type(session, type_id)
    custom_type.is_approved = True
    return await _save(session, custom_type)


async def unapprove_type(
    session: AsyncSession, type_id: uuid.UUID, admin: User
) -> CustomIssueTypeResponse:
    """Stop offering the type to citizens; its uses are still counted."""
    _ensure_state_admin(admin, "unapprove")
    custom_type = await _get_type(session, type_id)
    custom_type.is_approved = False
    return await _save(session, custom_type)


async def rename_type(
    session: AsyncSession, type_id: uuid.UUID, admin: User, label: str
) -> CustomIssueTypeResponse:
    """A new label, and the slug that goes with it; 409 when another type has that slug."""
    _ensure_state_admin(admin, "rename")
    label = label.strip()
    slug = build_custom_type_slug(label)
    if not slug:
        raise ValidationError("label", "must contain at least one letter or digit")
    repository = CustomIssueTypeRepository(session)
    custom_type = await _get_type(session, type_id)
    other = await repository.find_by_slug(slug)
    if other is not None and other.id != custom_type.id:
        raise ConflictError(f"Another issue type is already called '{other.label}'")
    custom_type.label = label
    custom_type.slug = slug
    try:
        return await _save(session, custom_type)
    except IntegrityError as error:
        # Another rename, or a citizen's first use of the label, took the slug meanwhile.
        await session.rollback()
        raise ConflictError("Another issue type already has this name") from error


async def delete_type(session: AsyncSession, type_id: uuid.UUID, admin: User) -> None:
    _ensure_state_admin(admin, "delete")
    custom_type = await _get_type(session, type_id)
    await session.delete(custom_type)
    await session.commit()
