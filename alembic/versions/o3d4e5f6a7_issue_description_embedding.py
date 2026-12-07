"""issues.description_embedding: the description's embedding, for duplicates by meaning

A new report whose description means the same as one filed within 50 m and 48 h is marked
its duplicate, whatever type either was given. The embedding (gemini-embedding-2) is stored
as REAL[] and compared in Python over those few nearby candidates: no pgvector. Existing
issues are not embedded (the owner's choice); they simply never match.

Revision ID: o3d4e5f6a7
Revises: n2c3d4e5f6
Create Date: 2026-12-07

"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "o3d4e5f6a7"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "n2c3d4e5f6"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "issues",
        sa.Column("description_embedding", postgresql.ARRAY(postgresql.REAL()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("issues", "description_embedding")
