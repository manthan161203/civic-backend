"""
FastAPI Dependencies
====================
Reusable dependency functions for authentication and role-based access control.

Admin Role Hierarchy (ascending privilege):
    citizen < worker < ward_admin < taluka_admin < district_admin < admin

Usage in route functions:
    current_user: User = Depends(get_current_user)               # any authenticated user
    current_user: User = Depends(require_role("admin"))          # super-admin only
    current_user: User = Depends(require_role("worker", "admin"))# worker or admin
    current_user: User = Depends(require_any_admin)              # any admin role
    current_user: User = Depends(require_min_role("ward_admin")) # ward_admin or above
"""

import hmac
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import ColumnElement, false as sql_false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.auth import ACCESS_COOKIE, CSRF_COOKIE, CSRF_HEADER
from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.logger import get_logger
from app.core.security import decode_access_token
from app.database import get_db
from app.models.user_model import User
from app.models.admin_override_model import AdminOverride
from app.models.location_model import Ward, Taluka
from app.services.utils import user_has_role

logger = get_logger("deps")

# auto_error off: a browser signed in with cookies sends no Authorization header.
bearer_scheme = HTTPBearer(auto_error=False)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Ordered from least to most privileged
ROLE_HIERARCHY = ["citizen", "worker", "ward_admin", "taluka_admin", "district_admin", "admin"]

# All roles that have some admin authority
ADMIN_ROLES = {"ward_admin", "taluka_admin", "district_admin", "admin"}


def _access_token(request: Request, credentials: Optional[HTTPAuthorizationCredentials]) -> str:
    """The bearer token, or else the access cookie of a console signed in with cookies.

    A cookie is sent by the browser on its own, so a write authenticated by one must also
    carry the CSRF cookie's value in ``X-CSRF-Token``, which another site cannot read.
    """
    if credentials is not None:
        return credentials.credentials
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    if request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        expected = request.cookies.get(CSRF_COOKIE, "")
        if not sent or not expected or not hmac.compare_digest(sent, expected):
            logger.warning(
                "Cookie-authenticated %s refused: CSRF token missing or wrong", request.method
            )
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF check failed")
    return token


def _read_token_claims(token: str) -> tuple[str, dict]:
    """The user id and claims of a valid access token; 401 for anything else."""
    payload = decode_access_token(token)
    if not payload:
        logger.warning("Token validation failed: invalid or expired JWT")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    user_id = payload.get("sub")
    if not user_id:
        logger.warning("Token validation failed: missing 'sub' claim")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )
    return user_id, payload


def _ensure_token_is_current(user: Optional[User], user_id: str, payload: dict) -> User:
    """401 unless the user exists, is active, and the token is newer than their cutoff."""
    if user is None:
        logger.warning("Token references unknown or inactive user: %s", user_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    # Access tokens are stateless, so revoking a refresh token does nothing to
    # them. `tokens_valid_from` is bumped whenever the user's credentials change
    # or an admin deactivates them, which retires every token issued before that
    # instant. Tokens minted before this field existed carry no `iat`; treat a
    # missing `iat` as "older than any cutoff" rather than trusting it.
    if user.tokens_valid_from is not None:
        issued_at = payload.get("iat")
        if (
            issued_at is None
            or datetime.fromtimestamp(issued_at, tz=timezone.utc) < user.tokens_valid_from
        ):
            logger.warning("Token rejected: issued before credential cutoff for user %s", user_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired, please sign in again",
            )

    return user


def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Validate the bearer token (or the console's access cookie) and return the user."""
    user_id, payload = _read_token_claims(_access_token(request, credentials))
    user = db.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
    return _ensure_token_is_current(user, user_id, payload)


async def get_current_user_async(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_async_session),
) -> User:
    """``get_current_user`` for ``/api/v1`` routes, which run on the async session."""
    user_id, payload = _read_token_claims(_access_token(request, credentials))
    user = await session.scalar(select(User).where(User.id == user_id, User.is_active.is_(True)))
    return _ensure_token_is_current(user, user_id, payload)


def require_role_async(*roles: UserRole):
    """``require_role`` for ``/api/v1`` routes: 403 unless the user has one of ``roles``."""

    async def _check(current_user: User = Depends(get_current_user_async)) -> User:
        if current_user.role not in roles:
            logger.warning(
                "Access denied for user %s (role=%s, required=%s)",
                current_user.id,
                current_user.role,
                roles,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required roles: {', '.join(roles)}",
            )
        return current_user

    return _check


def require_role(*roles: str):
    """Dependency factory that enforces exact role-based access control.

    Args:
        *roles: One or more allowed role strings.

    Raises:
        HTTPException 401: Not authenticated.
        HTTPException 403: Role not in allowed list.
    """

    def _check(current_user: User = Depends(get_current_user)) -> User:
        if not user_has_role(current_user, list(roles)):
            logger.warning(
                f"Access denied for user {current_user.id} "
                f"(role={current_user.role}, required={roles})"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required roles: {', '.join(roles)}",
            )
        return current_user

    return _check


def require_any_admin(current_user: User = Depends(get_current_user)) -> User:
    """Allow any admin role (ward_admin, taluka_admin, district_admin, admin).

    Raises:
        HTTPException 403: If the user is not an admin of any level.
    """
    if not user_has_role(current_user, list(ADMIN_ROLES)):
        logger.warning(f"Admin access denied for user {current_user.id} (role={current_user.role})")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Admin role required.",
        )
    return current_user


def require_min_role(min_role: str):
    """Dependency factory: allow the given role and all higher-privilege roles.

    E.g. require_min_role("ward_admin") allows ward_admin, taluka_admin, district_admin, admin.

    Args:
        min_role: Minimum required role string.
    """
    try:
        min_level = ROLE_HIERARCHY.index(min_role)
    except ValueError:
        raise ValueError(f"Unknown role: {min_role}")

    def _check(current_user: User = Depends(get_current_user)) -> User:
        try:
            user_level = ROLE_HIERARCHY.index(current_user.role)
        except ValueError:
            user_level = -1

        if user_level < min_level:
            logger.warning(
                f"Insufficient privilege for user {current_user.id} "
                f"(role={current_user.role}, required>={min_role})"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Minimum role required: {min_role}",
            )
        return current_user

    return _check


# Sentinel key meaning "this admin has a scoped role but no scope assigned, so
# they may see nothing". Distinct from {} , which means "unrestricted".
DENY_ALL = "__deny_all__"

SCOPED_ADMIN_ROLES = ("district_admin", "taluka_admin", "ward_admin")


# ── Override grants ──────────────────────────────────────────────────────────
#
# A super admin may grant a sub-admin access to another ward, taluka or district
# (/api/v1/admin/overrides). The grants were stored and listed but no scope check
# read them, so they changed nothing. Each scope helper below now allows the admin's
# own area OR any place covered by a live grant: not revoked and not expired, by the
# database clock. A taluka grant covers its wards; a district grant its talukas and
# their wards.


def _granted_place_ids(admin_id: uuid.UUID, scope_level: str):
    return select(AdminOverride.target_scope_id).where(
        AdminOverride.granted_to_admin_id == admin_id,
        AdminOverride.scope_level == scope_level,
        AdminOverride.revoked_at.is_(None),
        or_(AdminOverride.override_until.is_(None), AdminOverride.override_until > func.now()),
    )


def _granted_district_ids(admin_id: uuid.UUID):
    return _granted_place_ids(admin_id, "district").scalar_subquery()


def _granted_taluka_ids(admin_id: uuid.UUID):
    return (
        select(Taluka.id)
        .where(
            or_(
                Taluka.id.in_(_granted_place_ids(admin_id, "taluka").scalar_subquery()),
                Taluka.district_id.in_(_granted_district_ids(admin_id)),
            )
        )
        .scalar_subquery()
    )


def granted_ward_ids(admin_id: uuid.UUID):
    """The wards inside the admin's live override grants, as a subquery."""
    return (
        select(Ward.id)
        .where(
            or_(
                Ward.id.in_(_granted_place_ids(admin_id, "ward").scalar_subquery()),
                Ward.taluka_id.in_(_granted_taluka_ids(admin_id)),
            )
        )
        .scalar_subquery()
    )


def _granted_area(admin_id: uuid.UUID, model) -> ColumnElement[bool]:
    """Rows of ``model`` inside the admin's live grants, through whichever place columns it has."""
    conditions = [model.ward_id.in_(granted_ward_ids(admin_id))]
    if hasattr(model, "taluka_id"):
        conditions.append(model.taluka_id.in_(_granted_taluka_ids(admin_id)))
    if hasattr(model, "district_id"):
        conditions.append(model.district_id.in_(_granted_district_ids(admin_id)))
    return or_(*conditions)


def get_admin_scope_filter(admin_user: User) -> dict:
    """Return a dict of Issue field filters matching the admin's geographic scope.

    Returns:
        Dict suitable for use with SQLAlchemy filter kwargs, e.g.
        ``{"ward_id": uuid}``  for a ward_admin,
        ``{}``                 for a super-admin (no filter = see everything),
        ``{DENY_ALL: True}``   for a scoped admin with no scope assigned.

    The last case used to return ``{}`` as well — the same value that means
    *unrestricted*. So a ward_admin whose ``ward_id`` was never set did not get a
    narrowed view, they got every issue in the system. Since a fresh database has
    no location hierarchy at all, that was the default state for any admin
    created before the wards were seeded. Fail closed instead.
    """
    if admin_user.role == "admin":
        return {}
    if admin_user.role == "district_admin" and admin_user.district_id:
        return {"district_id": admin_user.district_id}
    if admin_user.role == "taluka_admin" and admin_user.taluka_id:
        return {"taluka_id": admin_user.taluka_id}
    if admin_user.role == "ward_admin" and admin_user.ward_id:
        return {"ward_id": admin_user.ward_id}
    if admin_user.role in SCOPED_ADMIN_ROLES:
        logger.error(
            "Admin %s has role %s but no scope assigned — denying all scoped access",
            admin_user.id,
            admin_user.role,
        )
        return {DENY_ALL: True}
    return {}


def _own_area(admin_user: User, model) -> Optional[ColumnElement[bool]]:
    """The admin's own area on ``model``; None means unrestricted (the super admin)."""
    scope = get_admin_scope_filter(admin_user)
    if not scope:
        return None
    if scope.get(DENY_ALL):
        return sql_false()
    if "ward_id" in scope:
        return model.ward_id == scope["ward_id"]
    if "taluka_id" in scope:
        if hasattr(model, "taluka_id"):
            return model.taluka_id == scope["taluka_id"]
        # The model only has ward_id: resolve through the Ward table.
        ward_ids = select(Ward.id).where(Ward.taluka_id == scope["taluka_id"]).scalar_subquery()
        return model.ward_id.in_(ward_ids)
    if hasattr(model, "district_id"):
        return model.district_id == scope["district_id"]
    # The model only has ward_id: resolve through Ward and Taluka.
    taluka_ids = (
        select(Taluka.id).where(Taluka.district_id == scope["district_id"]).scalar_subquery()
    )
    ward_ids = select(Ward.id).where(Ward.taluka_id.in_(taluka_ids)).scalar_subquery()
    return model.ward_id.in_(ward_ids)


def apply_admin_scope(query, admin_user: User, model):
    """Limit a query to the admin's geographic scope, and to the places they were granted.

    Handles models that store all three place columns (district_id, taluka_id, ward_id)
    as well as models that only have ward_id (e.g. Issue), where taluka and district scope
    is resolved through the Ward → Taluka hierarchy.

    Args:
        query:      Active SQLAlchemy query or select().
        admin_user: The authenticated admin user.
        model:      The ORM model being queried.

    Returns:
        The filtered query.
    """
    own_area = _own_area(admin_user, model)
    if own_area is None:
        return query
    return query.filter(or_(own_area, _granted_area(admin_user.id, model)))


def user_in_area(
    *,
    district_id: Optional[uuid.UUID] = None,
    taluka_id: Optional[uuid.UUID] = None,
    ward_id: Optional[uuid.UUID] = None,
) -> ColumnElement[bool]:
    """A condition matching users whose recorded place lies inside one area.

    Workers often have only a ward recorded, so a taluka also matches through its
    wards and a district through its talukas and their wards. With no area given
    it matches nothing.
    """
    if ward_id is not None:
        return User.ward_id == ward_id
    if taluka_id is not None:
        taluka_ward_ids = select(Ward.id).where(Ward.taluka_id == taluka_id).scalar_subquery()
        return or_(User.taluka_id == taluka_id, User.ward_id.in_(taluka_ward_ids))
    if district_id is not None:
        district_taluka_ids = (
            select(Taluka.id).where(Taluka.district_id == district_id).scalar_subquery()
        )
        district_ward_ids = (
            select(Ward.id).where(Ward.taluka_id.in_(district_taluka_ids)).scalar_subquery()
        )
        return or_(
            User.district_id == district_id,
            User.taluka_id.in_(district_taluka_ids),
            User.ward_id.in_(district_ward_ids),
        )
    return sql_false()


def user_scope_filter(admin_user: User) -> list:
    """Build SQLAlchemy filter conditions for User queries based on admin scope.

    Returns an empty list only for the super-admin, who is genuinely
    unrestricted. A scoped admin role whose scope column is NULL gets a filter
    that matches nothing.

    That last case used to return ``[]`` as well, which callers apply as "no
    filter" — so a ward_admin whose ``ward_id`` had never been set did not get a
    narrower view of the system, they got the *whole* system. Fail closed.
    """
    if admin_user.role == "admin":
        return []
    if admin_user.role not in SCOPED_ADMIN_ROLES:
        return []
    own_area: ColumnElement[bool]
    if admin_user.role == "district_admin" and admin_user.district_id:
        own_area = user_in_area(district_id=admin_user.district_id)
    elif admin_user.role == "taluka_admin" and admin_user.taluka_id:
        own_area = user_in_area(taluka_id=admin_user.taluka_id)
    elif admin_user.role == "ward_admin" and admin_user.ward_id:
        own_area = user_in_area(ward_id=admin_user.ward_id)
    else:
        logger.error(
            "Admin %s has role %s but no scope assigned — denying all scoped access",
            admin_user.id,
            admin_user.role,
        )
        own_area = sql_false()
    granted_area = or_(
        User.ward_id.in_(granted_ward_ids(admin_user.id)),
        User.taluka_id.in_(_granted_taluka_ids(admin_user.id)),
        User.district_id.in_(_granted_district_ids(admin_user.id)),
    )
    return [or_(own_area, granted_area)]
