"""indexes for the hot reads, trigram search, and unique keys for districts, talukas and wards

The map and the duplicate check searched issues by a latitude/longitude box with no
index, search used ``ILIKE '%text%'`` (a full scan), and creating a place checked
"does it exist?" before inserting, so two admins could create the same ward. See
``app/models/issue_model.py``, ``user_model.py`` and ``location_model.py``.

Indexes are built ``CONCURRENTLY`` so a production ``issues`` table stays writable while
they build; that needs an autocommit block, outside Alembic's transaction.

The unique keys refuse to apply while duplicates exist, with a message saying which;
merge or rename those rows first.

Revision ID: g5b6c7d8e9
Revises: f4a5b6c7d8
Create Date: 2026-12-04

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "g5b6c7d8e9"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "f4a5b6c7d8"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DUPLICATE_CHECKS = {
    "districts": "SELECT name, state_name FROM districts GROUP BY 1, 2 HAVING count(*) > 1",
    "talukas": "SELECT district_id, name FROM talukas GROUP BY 1, 2 HAVING count(*) > 1",
    "wards": "SELECT taluka_id, ward_number FROM wards GROUP BY 1, 2 HAVING count(*) > 1",
}

LIVE = sa.text("is_deleted = false")


def _refuse_duplicates() -> None:
    connection = op.get_bind()
    for table, query in DUPLICATE_CHECKS.items():
        duplicates = connection.execute(sa.text(query)).fetchall()
        if duplicates:
            raise RuntimeError(
                f"{table} has duplicate rows {[tuple(row) for row in duplicates[:10]]}; "
                "merge or rename them before upgrading."
            )


def upgrade() -> None:
    _refuse_duplicates()
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_unique_constraint("uq_districts_name_state", "districts", ["name", "state_name"])
    op.create_unique_constraint("uq_talukas_district_name", "talukas", ["district_id", "name"])
    op.create_unique_constraint("uq_wards_taluka_number", "wards", ["taluka_id", "ward_number"])

    with op.get_context().autocommit_block():
        op.create_index(
            "ix_issues_live_location",
            "issues",
            ["latitude", "longitude"],
            postgresql_where=LIVE,
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_issues_parent_issue_id", "issues", ["parent_issue_id"], postgresql_concurrently=True
        )
        op.create_index(
            "ix_issues_ward_status_created",
            "issues",
            ["ward_id", "status", "created_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_issues_reporter_created",
            "issues",
            ["reporter_id", "created_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_issues_live_upvotes",
            "issues",
            ["upvote_count"],
            postgresql_where=LIVE,
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_issues_description_trgm",
            "issues",
            ["description"],
            postgresql_using="gin",
            postgresql_ops={"description": "gin_trgm_ops"},
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_issues_address_trgm",
            "issues",
            ["address"],
            postgresql_using="gin",
            postgresql_ops={"address": "gin_trgm_ops"},
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_users_active_role",
            "users",
            ["role"],
            postgresql_where=sa.text("is_active"),
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_users_active_citizen_home",
            "users",
            ["latitude", "longitude"],
            postgresql_where=sa.text("role = 'citizen' AND is_active"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for index, table in (
            ("ix_users_active_citizen_home", "users"),
            ("ix_users_active_role", "users"),
            ("ix_issues_address_trgm", "issues"),
            ("ix_issues_description_trgm", "issues"),
            ("ix_issues_live_upvotes", "issues"),
            ("ix_issues_reporter_created", "issues"),
            ("ix_issues_ward_status_created", "issues"),
            ("ix_issues_parent_issue_id", "issues"),
            ("ix_issues_live_location", "issues"),
        ):
            op.drop_index(index, table_name=table, postgresql_concurrently=True)
    op.drop_constraint("uq_wards_taluka_number", "wards", type_="unique")
    op.drop_constraint("uq_talukas_district_name", "talukas", type_="unique")
    op.drop_constraint("uq_districts_name_state", "districts", type_="unique")
