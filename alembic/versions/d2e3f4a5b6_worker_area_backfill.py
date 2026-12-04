"""users: fill in a worker's taluka and district from their ward

Workers were often created with only ``ward_id``, so every query that compared
``users.taluka_id`` or ``users.district_id`` with an admin's area missed them: a
district admin could not see or assign their own workers. The scope filter now
also matches through the ward (``app/core/deps.py``, ``user_in_area``), and this
migration makes the stored columns agree with the ward for existing workers.

Only empty columns are filled, and only for workers. Admins keep exactly the
columns they have, because some legacy code chooses an admin's scope by which
column is set.

Downgrade does nothing: which values were filled here cannot be told apart from
values that were set by hand, and the filled values are correct either way.

Revision ID: d2e3f4a5b6
Revises: c1d2e3f4a5
Create Date: 2026-12-04

"""

from typing import Sequence, Union

from alembic import op

revision: str = "d2e3f4a5b6"  # pragma: allowlist secret
down_revision: Union[str, Sequence[str], None] = "c1d2e3f4a5"  # pragma: allowlist secret
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE users AS worker
        SET taluka_id = COALESCE(worker.taluka_id, ward.taluka_id),
            district_id = COALESCE(worker.district_id, taluka.district_id)
        FROM wards AS ward
        JOIN talukas AS taluka ON taluka.id = ward.taluka_id
        WHERE worker.ward_id = ward.id
          AND worker.role = 'worker'
          AND (worker.taluka_id IS NULL OR worker.district_id IS NULL)
        """
    )


def downgrade() -> None:
    pass
