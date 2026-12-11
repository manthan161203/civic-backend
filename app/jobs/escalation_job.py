"""Escalate overdue issues up the admin tiers (SLA by priority)."""

from app.core.logger import get_logger
from app.core.time import now_utc
from app.constants.sla import DEFAULT_SLA_HOURS, SLA_HOURS_BY_PRIORITY
from app.utils.issue_type_label import build_issue_type_label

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
    from app.models.location_model import Taluka, Ward
    from app.models.user_model import User
    from app.constants.enums import ADMIN_ROLES
    from app.services.notification_service import notify_localized

    now = now or now_utc()
    escalated_count = 0

    open_issues = (
        db.query(Issue)
        .filter(
            Issue.status.in_(["open", "assigned", "in_progress"]),
            Issue.is_deleted.is_(False),
        )
        .all()
    )
    if not open_issues:
        return 0

    # Loaded once per pass, not once per issue. Each level alerts the admins of the
    # issue's own ward, taluka or district, plus the super admins; it used to alert every
    # district admin in the state at level 3, and every ward admin when the issue had no
    # ward at level 1.
    admins = db.query(User).filter(User.role.in_(list(ADMIN_ROLES)), User.is_active.is_(True)).all()
    super_admins = [admin for admin in admins if admin.role == "admin"]
    taluka_of_ward = dict(db.query(Ward.id, Ward.taluka_id).all())
    district_of_taluka = dict(db.query(Taluka.id, Taluka.district_id).all())

    def admins_of(role: str, column: str, area_id) -> list:
        if area_id is None:
            return list(super_admins)
        local = [a for a in admins if a.role == role and getattr(a, column) == area_id]
        return local + super_admins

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
            issue_type=build_issue_type_label(issue.issue_type, issue.custom_issue_type_label),
            ward=issue.ward or "unknown",
            sla_hours=sla_hours,
            hours_overdue=hours_overdue,
        )

        taluka_id = taluka_of_ward.get(issue.ward_id) if issue.ward_id else None
        district_id = district_of_taluka.get(taluka_id) if taluka_id else None
        if target_level == 1:
            key = "escalation_ward"
            target_admins = admins_of("ward_admin", "ward_id", issue.ward_id)
        elif target_level == 2:
            key = "escalation_taluka"
            target_admins = admins_of("taluka_admin", "taluka_id", taluka_id)
        else:
            key = "escalation_district"
            target_admins = admins_of("district_admin", "district_id", district_id)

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
            "ESCALATION L%s: Issue %s (%s, SLA=%sh) overdue by %sh",
            target_level,
            str(issue.id)[:8],
            issue.priority.upper(),
            sla_hours,
            hours_overdue,
        )

    if escalated_count > 0:
        db.commit()
        logger.info("Tiered escalation: %s issue(s) escalated", escalated_count)

    return escalated_count
