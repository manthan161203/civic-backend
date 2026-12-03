"""otps: hashed codes, a purpose per code, and an attempt counter

Codes were stored in plain text, worked for any flow (a login code could reset
a password), and could be guessed without limit. The table now stores an HMAC
of the code, the purpose it was sent for, and how many wrong guesses it has
taken. See ``app/services/otp_service.py``.

Existing rows are deleted rather than migrated: a plain-text code cannot be
turned into a purpose-bound hash after the fact, and every row expires within
ten minutes anyway. Anyone mid-sign-in requests a new code.

Revision ID: c1d2e3f4a5
Revises: b0c1d2e3f4
Create Date: 2026-12-03

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c1d2e3f4a5"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DELETE FROM otps")
    op.drop_column("otps", "code")
    op.add_column("otps", sa.Column("purpose", sa.String(length=20), nullable=False))
    op.add_column("otps", sa.Column("code_hash", sa.String(length=64), nullable=False))
    op.add_column(
        "otps",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_otps_purpose", "otps", "purpose IN ('login', 'password_reset', 'phone_change', 'aadhaar')"
    )
    op.create_index("ix_otps_phone_purpose", "otps", ["phone", "purpose"])


def downgrade() -> None:
    op.execute("DELETE FROM otps")
    op.drop_index("ix_otps_phone_purpose", table_name="otps")
    op.drop_constraint("ck_otps_purpose", "otps", type_="check")
    op.drop_column("otps", "attempt_count")
    op.drop_column("otps", "code_hash")
    op.drop_column("otps", "purpose")
    op.add_column("otps", sa.Column("code", sa.String(length=6), nullable=False))
