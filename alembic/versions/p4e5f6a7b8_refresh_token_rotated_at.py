"""refresh_tokens.rotated_at: when a refresh token was exchanged for a new pair

A rotated token presented again more than 30 seconds later was copied: refreshing it ends every
session of its user. ``is_revoked`` alone cannot tell rotation from sign-out, and a signed-out
token presented again is no sign of theft. Existing rows stay NULL.

Revision ID: p4e5f6a7b8
Revises: o3d4e5f6a7
Create Date: 2026-12-07

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "p4e5f6a7b8"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "o3d4e5f6a7"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "refresh_tokens", sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("refresh_tokens", "rotated_at")
