"""issues.started_at: when the worker started work on the issue

The timeline showed "Worker started working" at ``updated_at``, which every later change
moves, so after a resolution the assigned, started and blocked steps all read the
resolution time. Set when the issue moves to in progress, cleared when it opens again.
Existing rows stay NULL; their timeline step has no time.

Revision ID: q5s1t2a3r4
Revises: p4e5f6a7b8
Create Date: 2026-12-11

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q5s1t2a3r4"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "p4e5f6a7b8"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("issues", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("issues", "started_at")
