"""disputes: at most one active (open or under review) dispute per issue

Disputes were checked and then inserted, so two at once could both be saved. Extra active
disputes on an issue are rejected with a note, keeping the oldest open one; then a unique
partial index makes the rule hold. The downgrade drops the index; rejected duplicates stay
rejected.

Revision ID: j8e9f0a1b2
Revises: i7d8e9f0a1
Create Date: 2026-12-04

"""

from typing import Sequence, Union

from alembic import op

revision: str = "j8e9f0a1b2"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "i7d8e9f0a1"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DUPLICATE_NOTE = "Closed automatically: another dispute on this issue was already open."


def upgrade() -> None:
    op.execute(
        f"""
        UPDATE disputes SET status = 'rejected', admin_notes = '{DUPLICATE_NOTE}'
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY issue_id ORDER BY created_at, id
                ) AS position
                FROM disputes
                WHERE status IN ('open', 'under_review')
            ) AS ranked
            WHERE position > 1
        )
        """
    )
    op.create_index(
        "uq_disputes_one_active_per_issue",
        "disputes",
        ["issue_id"],
        unique=True,
        postgresql_where="status IN ('open', 'under_review')",
    )


def downgrade() -> None:
    op.drop_index("uq_disputes_one_active_per_issue", table_name="disputes")
