"""issue_flags: every flag names its issue, and a reader flags each thing once

Comment flags were saved without their issue, which hid them from every scoped admin;
they get it from their comment. Flags with neither are dropped. Repeated flags by one
reader are reduced to one, keeping a reviewed or dismissed flag over a pending one and
then the oldest. The downgrade drops the indexes and the NOT NULL; removed duplicates
do not come back.

Revision ID: i7d8e9f0a1
Revises: h6c7d8e9f0
Create Date: 2026-12-04

"""

from typing import Sequence, Union

from alembic import op

revision: str = "i7d8e9f0a1"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "h6c7d8e9f0"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE issue_flags AS flag
        SET issue_id = comment.issue_id
        FROM issue_comments AS comment
        WHERE flag.comment_id = comment.id AND flag.issue_id IS NULL
        """
    )
    op.execute("DELETE FROM issue_flags WHERE issue_id IS NULL")
    op.execute(
        """
        DELETE FROM issue_flags
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY reporter_id, issue_id, comment_id
                    ORDER BY (status = 'pending'), created_at, id
                ) AS position
                FROM issue_flags
            ) AS ranked
            WHERE position > 1
        )
        """
    )
    op.alter_column("issue_flags", "issue_id", nullable=False)
    op.create_index(
        "uq_issue_flags_reporter_issue",
        "issue_flags",
        ["reporter_id", "issue_id"],
        unique=True,
        postgresql_where="comment_id IS NULL",
    )
    op.create_index(
        "uq_issue_flags_reporter_comment",
        "issue_flags",
        ["reporter_id", "comment_id"],
        unique=True,
        postgresql_where="comment_id IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_index("uq_issue_flags_reporter_comment", table_name="issue_flags")
    op.drop_index("uq_issue_flags_reporter_issue", table_name="issue_flags")
    op.alter_column("issue_flags", "issue_id", nullable=True)
