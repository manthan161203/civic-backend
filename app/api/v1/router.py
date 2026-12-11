"""Mounts every ``/api/v1`` router, in the order FastAPI must match them.

Static paths (``/issues/search``) must be registered before parameterised ones
(``/issues/{issue_id}``) of the same prefix; keep that order when adding a domain.
"""

from fastapi import APIRouter

from app.api.v1.routes.admin import account_routes as admin_account_routes
from app.api.v1.routes.admin import announcement_routes as admin_announcement_routes
from app.api.v1.routes.admin import citizen_routes as admin_citizen_routes
from app.api.v1.routes.admin import custom_issue_type_routes as admin_custom_issue_type_routes
from app.api.v1.routes.admin import dispute_routes as admin_dispute_routes
from app.api.v1.routes.admin import insight_routes as admin_insight_routes
from app.api.v1.routes.admin import issue_routes as admin_issue_routes
from app.api.v1.routes.admin import flag_routes as admin_flag_routes
from app.api.v1.routes.admin import geofence_routes as admin_geofence_routes
from app.api.v1.routes.admin import map_routes as admin_map_routes
from app.api.v1.routes.admin import message_routes as admin_message_routes
from app.api.v1.routes.admin import override_routes as admin_override_routes
from app.api.v1.routes.admin import reward_routes as admin_reward_routes
from app.api.v1.routes.admin import scope_routes as admin_scope_routes
from app.api.v1.routes.admin import survey_routes as admin_survey_routes
from app.api.v1.routes.admin import worker_complaint_routes as admin_worker_complaint_routes
from app.api.v1.routes.admin import worker_routes as admin_worker_routes
from app.api.v1.routes import (
    ai_routes,
    announcement_routes,
    auth_routes,
    chat_routes,
    custom_issue_type_routes,
    dispute_routes,
    issue_comment_routes,
    issue_feedback_routes,
    issue_routes,
    location_routes,
    notification_routes,
    profile_routes,
    public_routes,
    reward_routes,
    setup_routes,
    survey_routes,
    sync_routes,
    ward_subscription_routes,
    worker_complaint_routes,
    worker_routes,
    worker_task_routes,
)

from app.schemas.api_response_schemas import ApiResponse
from app.schemas.meta_schemas import ApiMetaResponse
from app.services.otp_delivery_service import is_phone_change_available

API_V1_PREFIX = "/api/v1"
API_VERSION = "1"

api_v1_router = APIRouter(prefix=API_V1_PREFIX)


@api_v1_router.get(
    "/meta",
    response_model=ApiResponse[ApiMetaResponse],
    summary="API version, and whether a phone-number change can be offered",
    tags=["Meta"],
)
def get_api_meta() -> ApiResponse[ApiMetaResponse]:
    return ApiResponse(
        data=ApiMetaResponse(version=API_VERSION, phone_change_enabled=is_phone_change_available())
    )


# Domain routers, in matching order (static paths before parameterised ones).
api_v1_router.include_router(setup_routes.router)
api_v1_router.include_router(auth_routes.router)
api_v1_router.include_router(profile_routes.router)
api_v1_router.include_router(location_routes.router)
api_v1_router.include_router(issue_routes.router)
api_v1_router.include_router(issue_comment_routes.router)
api_v1_router.include_router(issue_feedback_routes.router)
api_v1_router.include_router(chat_routes.router)
api_v1_router.include_router(ai_routes.router)
api_v1_router.include_router(dispute_routes.router)
api_v1_router.include_router(survey_routes.router)
api_v1_router.include_router(custom_issue_type_routes.router)
api_v1_router.include_router(worker_task_routes.router)
api_v1_router.include_router(worker_routes.router)
api_v1_router.include_router(worker_complaint_routes.router)
api_v1_router.include_router(reward_routes.router)
api_v1_router.include_router(notification_routes.router)
api_v1_router.include_router(ward_subscription_routes.router)
api_v1_router.include_router(announcement_routes.router)
api_v1_router.include_router(public_routes.router)
api_v1_router.include_router(sync_routes.router)
api_v1_router.include_router(admin_insight_routes.router)
api_v1_router.include_router(admin_issue_routes.router)
api_v1_router.include_router(admin_scope_routes.router)
api_v1_router.include_router(admin_dispute_routes.router)
api_v1_router.include_router(admin_survey_routes.router)
api_v1_router.include_router(admin_custom_issue_type_routes.router)
api_v1_router.include_router(admin_worker_complaint_routes.router)
api_v1_router.include_router(admin_reward_routes.router)
# After the reward routes: /admin/workers/leaderboard must match before /admin/workers/{worker_id}.
api_v1_router.include_router(admin_worker_routes.router)
api_v1_router.include_router(admin_citizen_routes.router)
api_v1_router.include_router(admin_account_routes.router)
api_v1_router.include_router(admin_override_routes.router)
api_v1_router.include_router(admin_message_routes.router)
api_v1_router.include_router(admin_announcement_routes.router)
api_v1_router.include_router(admin_geofence_routes.router)
api_v1_router.include_router(admin_flag_routes.router)
api_v1_router.include_router(admin_map_routes.router)
