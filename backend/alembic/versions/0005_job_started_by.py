"""jobs: record which user started a run

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("started_by_user_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_jobs_started_by_user_id_users", "jobs", "users", ["started_by_user_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_jobs_started_by_user_id", "jobs", ["started_by_user_id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_started_by_user_id", table_name="jobs")
    op.drop_constraint("fk_jobs_started_by_user_id_users", "jobs", type_="foreignkey")
    op.drop_column("jobs", "started_by_user_id")
