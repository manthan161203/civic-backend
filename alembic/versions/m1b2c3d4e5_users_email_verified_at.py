"""users.email_verified_at: whether Civic has confirmed the account's email address

Google sign-in linked a Google account to any existing account with the same email, but a
user can put any address on their own profile without proving it. Someone who saved another
person's address first then received that person's Google sign-ins. Linking now needs this
column to be set.

Existing admin accounts are marked verified: their addresses were set by the staff who run
Civic, and the admin console's Google sign-in needs them. Every other existing address stays
unverified until a code sent to it is used.

Revision ID: m1b2c3d4e5
Revises: l0a1b2c3d4
Create Date: 2026-12-07

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "m1b2c3d4e5"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "l0a1b2c3d4"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        "UPDATE users SET email_verified_at = now() "
        "WHERE email IS NOT NULL "
        "AND role IN ('admin', 'district_admin', 'taluka_admin', 'ward_admin')"
    )


def downgrade() -> None:
    op.drop_column("users", "email_verified_at")
