"""notifications (user_id, created_at) and users.fcm_token indexes

The inbox lists a user's notifications newest first and counts the unread ones. Migration
b1c2d3e4f5a6 created an index on ``notifications.user_id`` and f7bdeda7fdb3 dropped it in
its upgrade, so both reads scanned every user's notifications. The new index covers the
user filter and the order (Postgres reads a b-tree backwards for "newest first").

``users.fcm_token`` gets a plain index: signing in on a phone another account used clears
that token from the other account, and sign-out, password changes and dead tokens clear
it too.

Revision ID: l0a1b2c3d4
Revises: k9f0a1b2c3
Create Date: 2026-12-07

"""

from typing import Sequence, Union

from alembic import op

revision: str = "l0a1b2c3d4"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "k9f0a1b2c3"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_notifications_user_id_created_at", "notifications", ["user_id", "created_at"]
    )
    op.create_index("ix_users_fcm_token", "users", ["fcm_token"])


def downgrade() -> None:
    op.drop_index("ix_users_fcm_token", table_name="users")
    op.drop_index("ix_notifications_user_id_created_at", table_name="notifications")
