"""reward_transactions: pay the points owed for resolutions through PATCH

Only the worker task route paid for a resolution; an issue resolved through PATCH paid
the worker and the reporter nothing (B21). Every finished issue that still lacks them gets
the worker's ``resolve_issue`` (+30) and the reporter's ``issue_resolved`` (+20), dated
at the resolution. The existing unique index on (user, event, reference) makes this safe
to run beside rows the task route already wrote. Badges are not granted here; the next
award a user earns checks them. The downgrade deletes exactly the rows this added.

Revision ID: k9f0a1b2c3
Revises: j8e9f0a1b2
Create Date: 2026-12-07

"""

from typing import Sequence, Union

from alembic import op

revision: str = "k9f0a1b2c3"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "j8e9f0a1b2"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BACKFILL_NOTE = "Backfilled: a resolution that was never paid"
# The values of POINT_VALUES on the day this ran; a migration never imports app code.
RESOLVE_ISSUE_POINTS = 30
ISSUE_RESOLVED_POINTS = 20


def _backfill(event_type: str, points: int, user_column: str, role_filter: str) -> None:
    op.execute(
        f"""
        INSERT INTO reward_transactions
            (id, user_id, points, event_type, reference_id, note, created_at)
        SELECT gen_random_uuid(), issues.{user_column}, {points}, '{event_type}', issues.id,
               '{BACKFILL_NOTE}', COALESCE(issues.resolved_at, issues.updated_at, now())
        FROM issues
        JOIN users ON users.id = issues.{user_column} {role_filter}
        WHERE issues.status IN ('resolved', 'closed')
          AND issues.is_deleted = false
        ON CONFLICT (user_id, event_type, reference_id)
            WHERE reference_id IS NOT NULL DO NOTHING
        """
    )


def upgrade() -> None:
    # The worker is paid only if the account is a worker; the reporter is paid whatever their
    # role, as issue_command_service.announce_resolution does.
    _backfill(
        "resolve_issue", RESOLVE_ISSUE_POINTS, "assigned_worker_id", "AND users.role = 'worker'"
    )
    _backfill("issue_resolved", ISSUE_RESOLVED_POINTS, "reporter_id", "")


def downgrade() -> None:
    op.execute(f"DELETE FROM reward_transactions WHERE note = '{BACKFILL_NOTE}'")
