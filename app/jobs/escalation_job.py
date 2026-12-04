"""Escalate overdue issues up the admin tiers (SLA by priority)."""

from app.core.logger import get_logger
from app.core.time import now_utc
from app.constants.sla import DEFAULT_SLA_HOURS, SLA_HOURS_BY_PRIORITY
from app.services.utils import get_users_with_roles

logger = get_logger("jobs")


def run_escalation_pass(db, now=None) -> int:
    """Escalate every overdue open issue and notify the right admin tier.

    Extracted from the hourly loop so it can be called directly — by a test, or
    by an operator wanting to force a pass. The loop below is now only a timer.

    Args:
        db:  SQLAlchemy session.
        now: Override for the current time; defaults to :func:`now_utc`.

    Returns:
        Number of issues escalated.
    """
    from app.models.issue_model import Issue
    from app.models.location_model import Ward as WardModel
    from app.services.notification_service import notify_localized

    now = now or now_utc()
    escalated_count = 0

    open_issues = (
        db.query(Issue).filter(Issue.status.in_(["open", "assigned", "in_progress"])).all()
    )

    for issue in open_issues:
        sla_hours = SLA_HOURS_BY_PRIORITY.get(issue.priority, DEFAULT_SLA_HOURS)
        age_hours = (now - issue.created_at).total_seconds() / 3600
        current_level = issue.escalation_level or 0

        # Determine target escalation level based on SLA multiplier
        if age_hours >= sla_hours * 3 and current_level < 3:
            target_level = 3
        elif age_hours >= sla_hours * 2 and current_level < 2:
            target_level = 2
        elif age_hours >= sla_hours and current_level < 1:
            target_level = 1
        else:
            continue  # No escalation needed

        issue.is_escalated = True
        issue.escalated_at = now
        issue.escalation_level = target_level
        escalated_count += 1

        hours_overdue = round(age_hours - sla_hours, 1)
        tpl_kwargs = dict(
            issue_id_short=str(issue.id)[:8],
            issue_type=issue.issue_type,
            ward=issue.ward or "unknown",
            sla_hours=sla_hours,
            hours_overdue=hours_overdue,
        )

        # Level 1 -> ward admins
        if target_level == 1:
            key = "escalation_ward"
            target_admins = get_users_with_roles(["ward_admin", "admin"], db)
            if issue.ward_id:
                # Filter to only ward-specific admins or global admins
                target_admins = [
                    a for a in target_admins if a.ward_id == issue.ward_id or a.role == "admin"
                ]

        # Level 2 -> taluka admins
        elif target_level == 2:
            key = "escalation_taluka"
            target_admins = []
            if issue.ward_id:
                ward_obj = db.query(WardModel).filter(WardModel.id == issue.ward_id).first()
                if ward_obj and ward_obj.taluka_id:
                    all_taluka_admins = get_users_with_roles(["taluka_admin", "admin"], db)
                    target_admins = [
                        a
                        for a in all_taluka_admins
                        if a.taluka_id == ward_obj.taluka_id or a.role == "admin"
                    ]
            if not target_admins:
                target_admins = get_users_with_roles(["taluka_admin", "admin"], db)

        # Level 3 -> district admins + super admins
        else:
            key = "escalation_district"
            target_admins = get_users_with_roles(["district_admin", "admin"], db)

        for admin_user in target_admins:
            notify_localized(
                db=db,
                user=admin_user,
                key=key,
                notification_type="system",
                issue_id=str(issue.id),
                action_type="open_issue",
                **tpl_kwargs,
            )

        logger.warning(
            f"ESCALATION L{target_level}: Issue {str(issue.id)[:8]} "
            f"({issue.priority.upper()}, SLA={sla_hours}h) "
            f"overdue by {hours_overdue}h"
        )

    if escalated_count > 0:
        db.commit()
        logger.info(f"Tiered escalation: {escalated_count} issue(s) escalated")

    return escalated_count
