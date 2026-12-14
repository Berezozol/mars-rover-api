"""API usage statistics (stage 23, part B).

Three tables: ``api_usage_daily`` (requests per day, API version, route template and status
class), ``api_clients_seen`` (salted client hashes of the current day only) and
``api_clients_daily`` (number of different clients of a finished day). No addresses or
``User-Agent`` values are stored. The downgrade drops the three tables.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The primary key (day first) serves the range queries of the admin endpoint.
    op.create_table(
        "api_usage_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("api_version", sa.Text(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("status_class", sa.Text(), nullable=False),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("day", "api_version", "route", "status_class"),
    )
    op.create_table(
        "api_clients_seen",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("client_hash", sa.LargeBinary(), nullable=False),
        sa.PrimaryKeyConstraint("day", "client_hash"),
    )
    op.create_table(
        "api_clients_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("clients", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("day"),
    )


def downgrade() -> None:
    op.drop_table("api_clients_daily")
    op.drop_table("api_clients_seen")
    op.drop_table("api_usage_daily")
