"""Admin accounts below the caller, role changes, and deleting a user.

- A new or moved sub-admin's place must lie inside the caller's own area. Creating one
  checked nothing: a district admin could make a taluka admin for a taluka in another
  district. The place that matches the role is required, and the places above it are
  filled in from it, so the three columns cannot disagree.
- Who may delete whom is checked against the user's place through ``user_in_area``. It
  compared the user's own district or taluka column, so a district admin could not delete
  a worker recorded only by ward. Deleting ends every session and stops pushes.
- A worker who stops being a worker, by deletion or a role change, has their open tasks put
  back in the pool in one statement.
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import flush_or_conflict
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    ResourceNotFoundError,
    ValidationError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.location_model import District, Taluka
from app.models.user_model import User
from app.repositories.account_repository import AccountRepository
from app.repositories.admin_account_repository import SUB_ADMIN_ROLES, AdminAccountRepository
from app.repositories.location_repository import WardRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_account_schemas import (
    SubAdminCreateRequest,
    SubAdminUpdateRequest,
    UserRoleChangeRequest,
)
from app.schemas.api_response_schemas import PageResponse
from app.schemas.auth_schemas import UserResponse
from app.services.token_service import end_all_sessions

logger = get_logger(__name__)

PHONE_TAKEN_MESSAGE = "Phone number already registered"

# The admin roles each role may create, move or edit.
MANAGEABLE_ADMIN_ROLES: dict[str, frozenset[str]] = {
    UserRole.ADMIN: frozenset(SUB_ADMIN_ROLES),
    UserRole.DISTRICT_ADMIN: frozenset({UserRole.TALUKA_ADMIN, UserRole.WARD_ADMIN}),
    UserRole.TALUKA_ADMIN: frozenset({UserRole.WARD_ADMIN}),
}

# The roles each scoped admin may delete; the super admin may delete anyone but themselves.
DELETABLE_ROLES: dict[str, frozenset[str]] = {
    UserRole.DISTRICT_ADMIN: frozenset({UserRole.CITIZEN, UserRole.WORKER, UserRole.WARD_ADMIN}),
    UserRole.TALUKA_ADMIN: frozenset({UserRole.CITIZEN, UserRole.WORKER, UserRole.WARD_ADMIN}),
    UserRole.WARD_ADMIN: frozenset({UserRole.WORKER}),
}

Places = tuple[Optional[uuid.UUID], Optional[uuid.UUID], Optional[uuid.UUID]]


async def _resolve_places(
    session: AsyncSession,
    caller: User,
    role: str,
    *,
    ward_id: Optional[uuid.UUID],
    taluka_id: Optional[uuid.UUID],
    district_id: Optional[uuid.UUID],
) -> Places:
    """(ward, taluka, district) for an admin of ``role``, inside the caller's own area."""
    is_super = caller.role == UserRole.ADMIN
    if role == UserRole.WARD_ADMIN:
        if ward_id is None:
            raise ValidationError("ward_id", "is required for a ward admin")
        wards = WardRepository(session)
        place = await wards.find_place_ids(ward_id)
        if place is None:
            raise ResourceNotFoundError("Ward", ward_id)
        if not await wards.is_in_admin_scope(ward_id, caller):
            raise AuthorizationError("assign", "a ward outside your area")
        return ward_id, place[0], place[1]
    if role == UserRole.TALUKA_ADMIN:
        if taluka_id is None:
            raise ValidationError("taluka_id", "is required for a taluka admin")
        taluka = await session.get(Taluka, taluka_id)
        if taluka is None:
            raise ResourceNotFoundError("Taluka", taluka_id)
        if not is_super and taluka.district_id != caller.district_id:
            raise AuthorizationError("assign", "a taluka outside your district")
        return None, taluka_id, taluka.district_id
    if district_id is None:
        raise ValidationError("district_id", "is required for a district admin")
    if await session.get(District, district_id) is None:
        raise ResourceNotFoundError("District", district_id)
    if not is_super:
        raise AuthorizationError("assign", "a district")
    return None, None, district_id


def _ensure_may_manage(caller: User, role: str) -> None:
    if role not in MANAGEABLE_ADMIN_ROLES.get(caller.role, frozenset()):
        raise AuthorizationError("manage", f"a {role} account")


# ── Sub-admins ────────────────────────────────────────────────────────────────


async def create_sub_admin(
    session: AsyncSession, caller: User, request: SubAdminCreateRequest
) -> UserResponse:
    _ensure_may_manage(caller, request.role)
    ward_id, taluka_id, district_id = await _resolve_places(
        session,
        caller,
        request.role,
        ward_id=request.ward_id,
        taluka_id=request.taluka_id,
        district_id=request.district_id,
    )
    if await UserRepository(session).is_phone_taken(request.phone):
        raise ConflictError(PHONE_TAKEN_MESSAGE)
    sub_admin = User(
        phone=request.phone,
        name=request.name,
        role=request.role,
        language=request.language,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
        is_active=True,
    )
    session.add(sub_admin)
    await flush_or_conflict(session, PHONE_TAKEN_MESSAGE)
    await session.refresh(sub_admin)
    await session.commit()
    logger.info("Admin %s created %s %s", caller.id, request.role, sub_admin.id)
    return UserResponse.model_validate(sub_admin)


async def list_sub_admins(
    session: AsyncSession, caller: User, page: PageParams, *, role: Optional[str] = None
) -> PageResponse[UserResponse]:
    repository = AdminAccountRepository(session)
    admins, total = await repository.list_page(
        repository.select_sub_admins(caller, role=role), offset=page.offset, limit=page.size
    )
    return build_page([UserResponse.model_validate(admin) for admin in admins], total, page)


async def update_sub_admin(
    session: AsyncSession, caller: User, admin_id: uuid.UUID, request: SubAdminUpdateRequest
) -> UserResponse:
    if admin_id == caller.id:
        # A sub-admin satisfies their own scope, so they could otherwise move themselves.
        raise AuthorizationError("edit", "your own admin record")
    target = await AdminAccountRepository(session).find_for_update(admin_id, roles=SUB_ADMIN_ROLES)
    if target is None or not await UserRepository(session).is_inside_scope_of(admin_id, caller):
        raise ResourceNotFoundError("Admin", admin_id)
    _ensure_may_manage(caller, target.role)
    new_role = request.role or target.role
    _ensure_may_manage(caller, new_role)
    places_sent = (request.ward_id, request.taluka_id, request.district_id)
    if new_role != target.role or any(place is not None for place in places_sent):
        target.ward_id, target.taluka_id, target.district_id = await _resolve_places(
            session,
            caller,
            new_role,
            ward_id=request.ward_id or target.ward_id,
            taluka_id=request.taluka_id or target.taluka_id,
            district_id=request.district_id or target.district_id,
        )
        target.role = new_role
    if request.name is not None:
        target.name = request.name
    if request.phone is not None and request.phone != target.phone:
        if await UserRepository(session).is_phone_taken(request.phone, except_user_id=admin_id):
            raise ConflictError("Phone number already in use")
        target.phone = request.phone
    await flush_or_conflict(session, "Phone number already in use")
    await session.commit()
    logger.info("Admin %s updated admin %s", caller.id, admin_id)
    return UserResponse.model_validate(target)


# ── Roles and deletion ────────────────────────────────────────────────────────


async def change_role(
    session: AsyncSession, caller: User, user_id: uuid.UUID, request: UserRoleChangeRequest
) -> UserResponse:
    """The super admin changes anyone's role but their own."""
    if user_id == caller.id:
        raise ValidationError("user_id", "Cannot change your own role")
    user = await AdminAccountRepository(session).find_for_update(user_id)
    if user is None or not user.is_active:
        raise ResourceNotFoundError("User", user_id)
    old_role = user.role
    if old_role == UserRole.WORKER and request.role != UserRole.WORKER:
        # A former worker's tasks would otherwise wait on someone who no longer works them.
        await AccountRepository(session).release_open_assignments(user_id)
    user.role = request.role
    await session.commit()
    logger.info(
        "Admin %s changed user %s from %s to %s", caller.id, user_id, old_role, request.role
    )
    return UserResponse.model_validate(user)


async def delete_user(session: AsyncSession, caller: User, user_id: uuid.UUID) -> None:
    """Deactivate the account for good: sessions end, pushes stop, a worker's tasks reopen."""
    if user_id == caller.id:
        raise ValidationError(
            "user_id", "Cannot delete your own account. Contact support to deactivate your account."
        )
    user = await AdminAccountRepository(session).find_for_update(user_id)
    if user is None:
        raise ResourceNotFoundError("User", user_id)
    if caller.role != UserRole.ADMIN:
        if user.role not in DELETABLE_ROLES.get(caller.role, frozenset()):
            raise AuthorizationError("delete", f"a {user.role} account")
        if not await UserRepository(session).is_inside_scope_of(user_id, caller):
            raise AuthorizationError("delete", "a user outside your area")
    user.is_active = False
    # A pending invitation would let the account sign in and undo this.
    user.must_change_password = False
    user.invitation_sent_at = None
    await end_all_sessions(session, user_id)
    released = 0
    if user.role == UserRole.WORKER:
        released = await AccountRepository(session).release_open_assignments(user_id)
    await session.commit()
    logger.warning(
        "Admin %s (%s) deleted user %s (%s); %d tasks released",
        caller.id,
        caller.role,
        user_id,
        user.role,
        released,
    )
