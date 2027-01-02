"""Index photos (rover_id, camera_id, taken_at DESC, id DESC) for per-camera taken_at sorts.

A v2 ``sort=-taken_at`` / ``sort=taken_at`` list with several cameras is split into one query per
camera; for a long-silent camera ``ix_photos_rover_id_taken_at`` was scanned almost entirely
before the page was found, and the request timed out. Built and dropped CONCURRENTLY outside the
migration transaction, so upserts into photos are not blocked. An interrupted build leaves an
INVALID index; running the upgrade again drops it and builds a new one (as in 0014).

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "ix_photos_rover_id_camera_id_taken_at"


def _index_state() -> bool | None:
    """None if the index does not exist, else whether it is VALID."""
    row = op.get_bind().execute(
        sa.text("SELECT i.indisvalid FROM pg_index i WHERE i.indexrelid = to_regclass(:name)"),
        {"name": INDEX_NAME},
    )
    return row.scalar_one_or_none()


def upgrade() -> None:
    with op.get_context().autocommit_block():
        state = _index_state()
        if state is False:
            op.drop_index(INDEX_NAME, table_name="photos", postgresql_concurrently=True)
        if state is not True:
            op.create_index(
                INDEX_NAME,
                "photos",
                ["rover_id", "camera_id", sa.text("taken_at DESC"), sa.text("id DESC")],
                unique=False,
                postgresql_concurrently=True,
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(INDEX_NAME, table_name="photos", postgresql_concurrently=True)
