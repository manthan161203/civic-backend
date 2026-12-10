"""AI moderation: flags raised by AI in the moderation queue, and what has been moderated

``issue_flags`` held only citizens' reports. AI moderation of comments and issue descriptions
adds its findings to the same queue: ``source`` says who raised a flag, and ``reporter_id`` is
NULL for an AI flag (a check keeps it required for a citizen's). AI flags an issue or a comment
once (two partial unique indexes).

``moderated_at`` on issues and comments records when AI moderation read the text; the jobs
process sweeps the rows where it is NULL. Existing rows are marked moderated so the first
sweep does not send the whole history to the model.

Revision ID: n2c3d4e5f6
Revises: m1b2c3d4e5
Create Date: 2026-12-07

"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "n2c3d4e5f6"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "m1b2c3d4e5"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FLAG_SOURCE = postgresql.ENUM("citizen", "ai", name="flag_source", create_type=False)


def upgrade() -> None:
    FLAG_SOURCE.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "issue_flags",
        sa.Column("source", FLAG_SOURCE, nullable=False, server_default="citizen"),
    )
    op.alter_column("issue_flags", "reporter_id", existing_type=sa.UUID(), nullable=True)
    op.create_check_constraint(
        "ck_issue_flags_citizen_reporter",
        "issue_flags",
        "source = 'ai' OR reporter_id IS NOT NULL",
    )
    op.create_index(
        "uq_issue_flags_ai_issue",
        "issue_flags",
        ["issue_id"],
        unique=True,
        postgresql_where=sa.text("source = 'ai' AND comment_id IS NULL"),
    )
    op.create_index(
        "uq_issue_flags_ai_comment",
        "issue_flags",
        ["comment_id"],
        unique=True,
        postgresql_where=sa.text("source = 'ai' AND comment_id IS NOT NULL"),
    )

    for table in ("issues", "issue_comments"):
        op.add_column(table, sa.Column("moderated_at", sa.DateTime(timezone=True), nullable=True))
        op.execute(f"UPDATE {table} SET moderated_at = now()")
        op.create_index(
            f"ix_{table}_awaiting_moderation",
            table,
            ["created_at"],
            postgresql_where=sa.text("moderated_at IS NULL"),
        )


def downgrade() -> None:
    for table in ("issue_comments", "issues"):
        op.drop_index(f"ix_{table}_awaiting_moderation", table_name=table)
        op.drop_column(table, "moderated_at")
    op.drop_index("uq_issue_flags_ai_comment", table_name="issue_flags")
    op.drop_index("uq_issue_flags_ai_issue", table_name="issue_flags")
    op.drop_constraint("ck_issue_flags_citizen_reporter", "issue_flags", type_="check")
    # AI flags have no reporter and cannot stay once the column is required again.
    op.execute("DELETE FROM issue_flags WHERE source = 'ai'")
    op.alter_column("issue_flags", "reporter_id", existing_type=sa.UUID(), nullable=False)
    op.drop_column("issue_flags", "source")
    FLAG_SOURCE.drop(op.get_bind(), checkfirst=True)
